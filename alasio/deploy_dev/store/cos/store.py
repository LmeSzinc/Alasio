"""
The COS object store: the ObjectStore interface composed from the API layer.

This module does no HTTP of its own: every COS request is one method call of
CosApi (api.py). The store layer binds the API to a workspace prefix and maps
the answers of the bucket API to the verbs of ObjectStore:

- list() follows the pages of ListObjectsV2 through the API and turns the keys
  under the workspace prefix into relative keys; folder placeholders and keys
  of a sibling prefix are skipped;
- get() and verify() map a missing key (404 NoSuchKey, or a 404 without a code
  from the empty body of a HEAD) to ObjectNotFound and a missing bucket
  (404 NoSuchBucket) to BucketNotFound;
- put() validates the size against the single PUT limit and delegates the
  upload and the retry of the body to the API;
- delete() treats a missing key as a success (idempotent delete) and never
  swallows a missing bucket;
- remove_dirs() is a no-op: COS keys are flat and have no collections.

The retry of a transport error is the shared loop of AsyncHttpClient, used by
the API layer; this module implements no retry or backoff of its own.
"""

import itertools
import time

import trio

try:
    BaseExceptionGroup
except NameError:  # python 3.8 / 3.9
    from exceptiongroup import BaseExceptionGroup

from alasio.deploy_dev.store._base import (
    BucketNotFound, Capabilities, ListProgress, ObjectInfo, ObjectListing, ObjectNotFound, ObjectStore
)
from alasio.deploy_dev.store._base.store import _first_failure
from alasio.deploy_dev.store.cos.api import CosApi, CosError
from alasio.deploy_dev.store.cos.utils import (
    DEFAULT_TIMEOUT, MAX_PUT_SIZE, PAGE_SIZE, md5_from_etag, normalize_etag, normalize_prefix, parse_endpoint,
    parse_http_date, parse_iso8601, validate_relative
)

__all__ = [
    'CosError',
    'CosStore',
    'MAX_PUT_SIZE',
    'PAGE_SIZE',
    'md5_from_etag',
    'normalize_etag',
    'normalize_prefix',
    'parse_endpoint',
    'parse_http_date',
    'parse_iso8601',
    'validate_relative',
]


class CosStore(ObjectStore):
    """
    The objects of one bucket prefix, read and written through COS.

    The instance is bound to `prefix`; every key it takes is relative to it and
    every key it returns is relative to it, so a caller never builds a bucket
    key and never sees the physical layout. The API layer (self.api) speaks the
    COS object operations of the bucket; the methods here bind them to the
    workspace prefix and translate a missing key or bucket to the errors of the
    ObjectStore contract.

    Attributes:
        api (CosApi): The API client bound to the bucket and the credential
        prefix (str): Key prefix the store is bound to, '' for the bucket root
    """

    CAPABILITIES = Capabilities(
        dirs=False,
    )

    MAX_PUT_SIZE = MAX_PUT_SIZE
    PAGE_SIZE = PAGE_SIZE

    def __init__(
        self, bucket, region, secret_id, secret_key, token=None, endpoint=None,
        prefix='', client=None, clock=time.time, concurrency=None, timeout=DEFAULT_TIMEOUT,
    ):
        """
        Args:
            bucket (str): Name of the bucket, e.g. 'alasio-1250000000'
            region (str): Region of the bucket, e.g. 'ap-shanghai'
            secret_id (str): SecretId of the credential
            secret_key (str): SecretKey of the credential, never rendered
            token (str): Session token of a temporary credential. Defaults to
                None
            endpoint (str): Endpoint of the bucket, e.g. a local fake server of
                the tests. Defaults to None: https and the myqcloud host of the
                bucket and the region
            prefix (str): Key prefix the store is bound to, e.g.
                'pack/Author_Repo_master'. Defaults to ''
            client (AsyncHttpClient | httpx2.AsyncClient): Injected client, the
                API sends its requests with it and never closes it. Defaults to
                None: the store creates its client on the first request
            clock (Callable[[], float]): Source of the request time of the
                signature, frozen in tests. Defaults to time.time
            concurrency (int | dict): Overrides of the default concurrency
                dictionary of the channel, at least 1; see CosApi and
                DEFAULT_CONCURRENCY. Defaults to None: DEFAULT_CONCURRENCY
            timeout (float): Read/write timeout of one request in seconds.
                Defaults to DEFAULT_TIMEOUT

        Raises:
            ValueError: If a required argument is empty, an endpoint or a
                prefix is not usable, the concurrency is not usable or the
                timeout is not a number
        """
        self.api = CosApi(
            bucket, region, secret_id, secret_key, token=token, endpoint=endpoint,
            client=client, clock=clock, concurrency=concurrency, timeout=timeout)
        self.prefix = normalize_prefix(prefix)

    @property
    def bucket(self):
        """
        Returns:
            str: Name of the bucket
        """
        return self.api.bucket

    @property
    def region(self):
        """
        Returns:
            str: Region of the bucket
        """
        return self.api.region

    @property
    def scheme(self):
        """
        Returns:
            str: 'https', or 'http' for a local endpoint of a test
        """
        return self.api.scheme

    @property
    def host(self):
        """
        Returns:
            str: Host of the requests, without the port
        """
        return self.api.host

    @property
    def port(self):
        """
        Returns:
            int: Port of the requests, None when the url names none
        """
        return self.api.port

    @property
    def authority(self):
        """
        Returns:
            str: The value of the Host header of every request
        """
        return self.api.authority

    @property
    def timeout(self):
        """
        Returns:
            float: Read/write timeout of one request in seconds
        """
        return self.api.timeout

    @property
    def concurrency(self):
        """
        Returns:
            int: Requests in flight at once across the operations of the store
        """
        return self.api.concurrency

    # ------------------------------------------------------------------
    # the verbs of ObjectStore
    # ------------------------------------------------------------------

    async def list(self, on_progress=None):
        """
        Every object under the prefix of this store.

        The pages of ListObjectsV2 are followed one at a time on one shared
        nursery: a page task acquires a place of one trio.CapacityLimiter only
        around its own request, reports the page through on_progress right
        before the API call, releases the place and mounts the task of the next
        page on the same nursery. The nursery is the completion barrier, so no
        pending list is kept. This method filters the keys to the workspace
        prefix and drops the placeholder of a folder a console created (a key
        that ends with '/'), because a mirror serves files.

        Before each page request starts, on_progress is called inside the task,
        immediately before the API request, with the key '' (the prefix
        itself), its 1-based index in the listing sequence and the number of
        page requests known so far. The next page is only discovered after this
        answer, so total equals index on every page.

        Args:
            on_progress (Callable[[ListProgress], None]): Called once before
                every page request. Defaults to None

        Returns:
            ObjectListing: The objects and the Date of the first page

        Raises:
            BucketNotFound: If the bucket does not exist
            CosError: If a page fails or does not parse
        """
        objects = {}
        server_date = None
        limiter = trio.CapacityLimiter(self.api.concurrency)
        requests = itertools.count(1)
        discovered = 1

        async def process_page(token, nursery, task_status=trio.TASK_STATUS_IGNORED):
            """
            List one page and mount the next page on the nursery.

            Args:
                token (str): Continuation token of the page, None for the first
                nursery (trio.Nursery): Shared nursery of the listing
                task_status (TaskStatus): Startup status of nursery.start(),
                    so the caller waits until the page has been reported
            """
            nonlocal server_date, discovered
            # only the request holds a limiter place; filtering and mounting
            # the next page happen after the place is released
            async with limiter:
                index = next(requests)
                if on_progress is not None:
                    on_progress(ListProgress(key='', index=index, total=discovered))
                task_status.started()
                try:
                    page = await self.api.list_page(
                        self.prefix, page_size=self.PAGE_SIZE, continuation_token=token)
                except CosError as e:
                    raise self._translate('', e) from None
            if server_date is None:
                server_date = page.server_date
            for entry in page.entries:
                relative = self._relative(entry.key)
                if relative is None:
                    continue
                objects[relative] = ObjectInfo(
                    size=entry.size,
                    last_modified=entry.last_modified,
                    md5=md5_from_etag(entry.etag),
                )
            if page.truncated:
                discovered += 1
                await nursery.start(process_page, page.next_token, nursery)

        try:
            async with trio.open_nursery() as nursery:
                await nursery.start(process_page, None, nursery)
        except BaseExceptionGroup as group:
            raise _first_failure(group) from None
        return ObjectListing(
            objects=objects,
            server_date=server_date if server_date else time.time(),
        )

    async def get(self, relative):
        """
        Read one object.

        Args:
            relative (str): Relative key of the object

        Returns:
            bytes: Content of the object

        Raises:
            ObjectNotFound: If the object does not exist
            BucketNotFound: If the bucket does not exist
            CosError: If the read fails
        """
        key = self._object_key(relative)
        try:
            return await self.api.get(key)
        except CosError as e:
            raise self._translate(relative, e) from None

    async def put(
            self, relative, file, size, md5, content_type=None, cache_control=None,
            on_progress=None):
        """
        Write one object with a single PUT.

        The API writes the object, proves the transfer with Content-MD5 and
        reads the body again with a fresh open of the local file on every
        attempt of the shared retry loop. This method checks the single PUT
        limit of the store and maps the refusals of the bucket to the errors of
        the store.

        Args:
            relative (str): Relative key of the object
            file (str): Path of the local file to send
            size (int): Size of the file in bytes
            md5 (str): Lowercase hex MD5 of the content
            content_type (str): Content-Type of the object, DEFAULT_CONTENT_TYPE
                when None. Defaults to None
            cache_control (str): Cache-Control of the object, unset when None.
                Defaults to None
            on_progress (Callable[[], None]): Called once immediately before the
                first upload request of this call is sent, after the channel
                limiter is acquired and before the local file is opened.
                Defaults to None

        Returns:
            ObjectInfo: What the server reports about the written object

        Raises:
            BucketNotFound: If the bucket does not exist
            CosError: If the write fails: an object larger than the single PUT
                limit, a digest or a length the request cannot carry, a file
                that changed between the read of its digest and the upload, or
                a BadDigest answer of the server
        """
        key = self._object_key(relative)
        if size < 0:
            raise CosError(f'Size of "{relative}" is negative: {size}')
        if size > self.MAX_PUT_SIZE:
            raise CosError(
                f'Object "{relative}" is {size} bytes, larger than the single PUT '
                f'limit of {self.MAX_PUT_SIZE}; a multipart upload is not supported'
            )
        try:
            return await self.api.put(
                key, file, size, md5,
                content_type=content_type, cache_control=cache_control,
                on_progress=on_progress)
        except CosError as e:
            raise self._translate(relative, e) from None

    async def delete(self, relative, on_progress=None):
        """
        Delete one object, a missing key is a success.

        Args:
            relative (str): Relative key of the object
            on_progress (Callable[[], None]): Called once right before the first
                DELETE request is sent, after the channel limiter is acquired.
                Defaults to None

        Raises:
            BucketNotFound: If the bucket does not exist
            CosError: If the delete fails for another reason
        """
        key = self._object_key(relative)
        try:
            await self.api.delete(key, on_progress=on_progress)
        except CosError as e:
            translated = self._translate(relative, e)
            if isinstance(translated, ObjectNotFound):
                # the object of a cleanup run may already be gone: a second
                # run, or an object removed by hand, reaches the state the
                # caller wants
                return
            raise translated from None

    async def remove_dirs(self, relatives, on_progress=None):
        """
        COS keys are flat: there are no collections to remove.

        Args:
            relatives (Iterable[str]): Relative keys, ignored
            on_progress (Callable[[str], None]): Ignored: COS has no
                collections. Defaults to None
        """
        return

    async def aclose(self):
        """
        Close the API client of this store when the store created it.
        """
        await self.api.aclose()

    # ------------------------------------------------------------------
    # proving one object
    # ------------------------------------------------------------------

    async def verify(self, relative, md5, info, on_progress=None):
        """
        Prove that the stored object is the content with this MD5.

        An answer that already carries the MD5 of the content (the ETag of a
        single PUT and of a listing) is compared directly and costs no request.
        A COS object whose ETag is not an MD5 (a bucket with a KMS key) carries
        the CRC64 of the stored bytes on the answers of PUT and HEAD only: one
        HEAD compares that value with the one the PUT reported, so a reader
        sees the object that was written without downloading it. A listing
        carries no CRC64, so such an object cannot be proven from a listing
        alone and raises IncompleteStore.

        Args:
            relative (str): Relative key of the object
            md5 (str): Lowercase hex MD5 of the local file
            info (ObjectInfo): What the mirror reported about the key, e.g. the
                entry of a listing or the answer of a PUT
            on_progress (Callable[[], None]): Called once right before the HEAD
                request is sent, after the channel limiter is acquired; not
                called when the answer carries the MD5 already. Defaults to None

        Returns:
            bool: True when the stored object is proven to be this content,
                False when the server proves it is another content

        Raises:
            ObjectNotFound: If the object does not exist
            IncompleteStore: If neither the MD5 nor the checksum of the object
                proves its content
            CosError: If the HEAD fails
        """
        if info.md5:
            return info.md5 == md5.lower()
        if not info.checksum:
            # imported lazily: the store package does not depend on the publish
            # flow at import time
            from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
            raise IncompleteStore(
                f'{self._describe(relative)} is on the mirror with the size of the '
                f'local file but no MD5 or checksum that can be compared, so the '
                f'store cannot prove which of the two is the current one')
        key = self._object_key(relative)
        try:
            head = await self.api.head(key, on_progress=on_progress)
        except CosError as e:
            raise self._translate(relative, e) from None
        if not head.checksum:
            from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
            raise IncompleteStore(
                f'HEAD of "{self._describe(relative)}" reports no checksum, although '
                f'the PUT reported one, so the store cannot show that the write landed')
        return head.checksum == info.checksum

    # ------------------------------------------------------------------
    # keys and errors of the workspace
    # ------------------------------------------------------------------

    def _describe(self, relative):
        """
        Name an object of this store in a message.

        Args:
            relative (str): Relative key, '' for the bucket prefix itself

        Returns:
            str: The key with its prefix, or the bucket and prefix
        """
        if not relative:
            return f'{self.bucket}/{self.prefix}'
        return self.prefix + relative

    def _object_key(self, relative):
        """
        The full key of an object of this store.

        Args:
            relative (str): Relative key of the object

        Returns:
            str: Prefix and key, e.g. 'pack/Author_Repo/latest.pack'

        Raises:
            ValueError: If the key is not a plain relative path
        """
        validate_relative(relative)
        return self.prefix + relative

    def _relative(self, key):
        """
        Turn a key of a listing into the relative key of this store.

        Args:
            key (str): Key reported by the listing

        Returns:
            str: The key without the prefix, None for a key outside the prefix
                or for the placeholder of a folder
        """
        if not key.startswith(self.prefix):
            return None
        relative = key[len(self.prefix):]
        if not relative or relative.endswith('/'):
            # the placeholder of a folder a console created is not an object of
            # a workspace: a mirror serves files
            return None
        return relative

    def _translate(self, relative, error):
        """
        Map a refusal of the bucket API to the error of the store layer.

        A missing bucket and a missing key are both a 404, and the code of the
        error document is the only thing that tells them apart. The two are
        reported differently because they ask for different actions: a bucket
        that does not exist is a remote that has to be configured again, while a
        key that does not exist is a file that has to be written. A 404 without
        a code is the empty body of a HEAD, and is read as a missing key: a HEAD
        cannot answer which of the two it was.

        Args:
            relative (str): Relative key of the request, '' for a listing
            error (CosError): The refusal of the API

        Returns:
            StoreError: BucketNotFound for a missing bucket, ObjectNotFound for
                a missing key, the original CosError otherwise
        """
        if error.code == 'NoSuchBucket':
            return BucketNotFound(
                f'bucket "{self.bucket}" in region "{self.region}" does not exist '
                f'({error.code}): check the Bucket and Region of the remote'
            )
        if error.code == 'NoSuchKey' or (error.status == 404 and error.code is None):
            return ObjectNotFound(f'Object "{self._describe(relative)}" does not exist')
        return error
