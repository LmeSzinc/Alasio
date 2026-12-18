"""
The 123pan WebDAV store: the ObjectStore interface composed from the API layer.

This module does no HTTP of its own: every WebDAV request is one method call of
Pan123WebDavApi (api.py) and every direct-link read is one call of
Pan123CdnApi (api_cdn.py). The store layer binds the APIs to a workspace prefix
and composes the API operations into the verbs of ObjectStore:

- list() walks the collections with PROPFIND Depth 1, fetching the
  collections of one level concurrently, and filters the entries
  to the workspace; a workspace that does not exist yet is an empty listing
  (the base collection is checked to tell it from an unreachable BaseUrl);
- verify() proves the stored bytes of one object against a local MD5 with the
  server digest read from the API; a listing carries no digest, so this is
  the request that proves an existing object;
- verify_cdn() proves one object by reading its bytes back through the public
  direct link and hashing them locally. It is an internal channel of
  verify_many() and never replaces the WebDAV proof of a write;
- verify_many() schedules the skip proof over both channels at once: the
  WebDAV digest channel is filled first from the largest pending objects, and
  only when every WebDAV slot is busy does the direct link take the smallest
  eligible keys its bound admits; a direct-link failure falls back to WebDAV
  and consecutive failures open the breaker for the rest of the batch;
- put() is the composition of upload and verification: the API uploads the
  file, the API digest reads the MD5 of the stored bytes, and a digest that
  differs from the local MD5 uploads the file again, up to VERIFY_ATTEMPTS;
  missing parent collections are created with MKCOL before the upload;
- get() reads the object through the API redirect, map a 404 to ObjectNotFound;
- delete() maps the 404 of the API to a success (idempotent delete);
- remove_dirs() removes the empty candidate collections concurrently, one
  depth at a time, confirming each with PROPFIND Depth 1 before calling
  DELETE, because DELETE of a collection is recursive on 123pan.

Errors of the API are translated to the errors of the store layer:
Pan123WebDavError carries the status of the answer, a 404 of an object is
ObjectNotFound, a missing base collection is BucketNotFound, and a server that
stops reporting a digest raises IncompleteStore.
"""

import itertools
import time

import trio

try:
    BaseExceptionGroup
except NameError:  # python 3.8 / 3.9
    from exceptiongroup import BaseExceptionGroup

from alasio.deploy_dev.store._base import (
    BucketNotFound, Capabilities, ListProgress, ObjectInfo, ObjectListing, ObjectNotFound, ObjectStore, StoreError,
    VerifyProgress, VerifyResult
)
from alasio.deploy_dev.store._base.store import _first_failure
from alasio.deploy_dev.store.pan123webdav.api import (
    DEFAULT_TIMEOUT, DigestUnavailable, Pan123WebDavApi, Pan123WebDavError
)
from alasio.deploy_dev.store.pan123webdav.api_cdn import DEFAULT_READBACK_TIMEOUT, Pan123CdnApi, Pan123CdnError
from alasio.deploy_dev.store.pan123webdav.utils import (
    MD5_VALUE, normalize_decoded_path, normalize_prefix, parse_base_url, relative_from_href, validate_relative
)
from alasio.deploy_dev.store.pan123webdav.verify_queue import BatchState, VerifyQueue
from alasio.logger import logger

# consecutive direct-link failures that disable the channel for the rest of the
# batch, so a broken or unavailable direct link does not delay every remaining key
READBACK_FAILURE_LIMIT = 3


def build_forest(candidates):
    """
    Build the parent/child forest of candidate collections.

    Each candidate hangs off its nearest candidate ancestor; a candidate with
    no candidate ancestor is a root. Candidates of different trees have no
    ordering between them.

    Args:
        candidates (Iterable[str]): Relative folder keys, duplicates allowed

    Returns:
        tuple[dict[str, list[str]], list[str]]: Children map and roots, both in
            the order the candidates arrived
    """
    folders = list(dict.fromkeys(candidates))
    known = set(folders)
    children = {folder: [] for folder in folders}
    roots = []
    for folder in folders:
        parent = folder.rpartition('/')[0]
        while parent and parent not in known:
            parent = parent.rpartition('/')[0]
        if parent:
            children[parent].append(folder)
        else:
            roots.append(folder)
    return children, roots


class CdnVerifyUnavailable(StoreError):
    """
    Raised when the direct-link channel cannot prove an object right now.

    A missing object, a disabled direct link, a timeout, a refused status or a
    body whose length differs from the listing all mean the channel gave no
    answer, not that the object differs or is absent: the caller falls back to
    the WebDAV digest for that object.
    """


class Pan123WebDavStore(ObjectStore):
    """
    The objects of one WebDAV collection, read and written through WebDAV.

    The instance is bound to `prefix`; every key it takes and returns is
    relative to it. The API layer (self.api) speaks the WebDAV operations of
    123pan; the methods here aggregate those operations into the ObjectStore
    interface, including the upload -> verify -> re-upload cycle of put().

    Attributes:
        api (Pan123WebDavApi): The API client bound to the base URL
        cdn_api (Pan123CdnApi): The direct-link API client, None when CDN
            readback is disabled
        prefix (str): Collection prefix the store is bound to, '' for the base
            collection itself
        readback_max_bytes (int): Largest object the direct link may read back
    """

    CAPABILITIES = Capabilities(
        dirs=True,
    )

    # how many times put() uploads the file when the stored digest does not
    # prove the local content: the upload and the verification form one write
    # cycle, and a failed proof repeats the cycle until this bound
    VERIFY_ATTEMPTS = 3

    # consecutive direct-link failures that open the breaker for one batch
    READBACK_FAILURE_LIMIT = READBACK_FAILURE_LIMIT

    def __init__(
            self, base_url, username, password, prefix='', client=None, timeout=DEFAULT_TIMEOUT,
            concurrency=None, direct_base_url=None, readback_max_bytes=1 << 20,
            readback_timeout=DEFAULT_READBACK_TIMEOUT, cdn_concurrency=None):
        """
        Args:
            base_url (str): Base URL of the WebDAV collection, e.g.
                'https://webdav.123pan.cn/webdav'
            username (str): Basic auth username, never rendered
            password (str): Basic auth password, never rendered
            prefix (str): Collection prefix the store is bound to, e.g.
                'Author_Repo_master'. Defaults to ''
            client (AsyncHttpClient | httpx2.AsyncClient): Injected client, the
                APIs send their requests with it and never close it. Defaults to
                None: the clients are created on the first request
            timeout (float): Read/write timeout of one WebDAV request in seconds.
                Defaults to DEFAULT_TIMEOUT
            concurrency (dict | int): Overrides of the default concurrency
                dictionary of the channel, operation name -> int at least 1 or
                an integer limit of the whole channel; see Pan123WebDavApi.
                Defaults to None: DEFAULT_CONCURRENCY
            direct_base_url (str): Root URL of the public direct links, e.g.
                'https://vip.123pan.cn/{uid}/pack'. '' or None disables the
                CDN readback channel. Defaults to None
            readback_max_bytes (int): Largest object in bytes the direct link
                may read back; 0 disables the channel. Defaults to 1 << 20
            readback_timeout (float): Read/write timeout of one direct-link read
                in seconds. Defaults to DEFAULT_READBACK_TIMEOUT
            cdn_concurrency (dict | int): Overrides of the concurrency of the
                direct-link channel, separate from the WebDAV limiter. Defaults
                to None: DEFAULT_CONCURRENCY of Pan123CdnApi

        Raises:
            ValueError: If a base URL, the prefix, the username, a timeout, a
                concurrency or readback_max_bytes is not usable
        """
        if isinstance(readback_max_bytes, bool) or not isinstance(readback_max_bytes, int):
            raise ValueError(f'readback_max_bytes must be an integer: {readback_max_bytes!r}')
        if readback_max_bytes < 0:
            raise ValueError(f'readback_max_bytes must be non-negative: {readback_max_bytes}')
        self.api = Pan123WebDavApi(
            base_url, username, password, client=client, timeout=timeout,
            concurrency=concurrency)
        self.readback_max_bytes = readback_max_bytes
        self.cdn_api = None
        if direct_base_url:
            if not isinstance(direct_base_url, str):
                raise ValueError(f'CDN base url must be a string: {direct_base_url!r}')
            if readback_max_bytes == 0:
                # validate the configured URL even while the channel is off
                parse_base_url(direct_base_url, label='CDN')
            else:
                self.cdn_api = Pan123CdnApi(
                    direct_base_url, client=client, timeout=readback_timeout,
                    concurrency=cdn_concurrency)
        self.prefix = normalize_prefix(prefix)
        # collections already known to exist, as full keys relative to the base
        # URL (e.g. 'pack/Author_Repo/v1'). MKCOL is idempotent on 123pan, but a
        # run of hundreds of PUTs must not spend one request per parent on
        # every object
        self._known_dirs = set()
        # one lock per collection whose MKCOL may be in flight: concurrent put()
        # calls of one run share a single MKCOL instead of racing on the same
        # collection (two MKCOLs on one collection answer 423 Locked)
        self._dir_locks = {}

    @property
    def base_url(self):
        """
        Returns:
            str: Normalized base URL of the collection, no trailing slash
        """
        return self.api.base_url

    @property
    def origin(self):
        """
        Returns:
            str: Scheme and authority of the base URL
        """
        return self.api.origin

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
            dict: Operation name -> requests in flight at once
        """
        return self.api.concurrency

    @property
    def default_concurrency(self):
        """
        Returns:
            int: Requests in flight at once across every operation of the channel
        """
        return self.api.default_concurrency

    @property
    def limiter(self):
        """
        Returns:
            Limiter: The concurrency limiter of the WebDAV channel
        """
        return self.api.limiter

    # ------------------------------------------------------------------
    # the verbs of ObjectStore
    # ------------------------------------------------------------------

    async def list(self, on_progress=None):
        """
        Every object and collection under the prefix of this store.

        The walk starts at the workspace collection and lists each collection
        with PROPFIND Depth: 1 on one shared nursery: every task acquires a
        place of one trio.CapacityLimiter only while its own request is in
        flight, releases the place, and mounts its subcollections on the same
        nursery, so the nursery itself is the completion barrier and the walk
        cannot deadlock on a deep tree. A Depth: infinity listing is avoided on
        purpose: its truncation on a workspace of thousands of objects has not
        been established, while one Depth: 1 per collection reports every
        entry. A workspace collection that does not exist yet is the first
        publication: the base collection is checked, and the listing is empty
        when it exists. Every subcollection discovered by the walk is recorded
        in the listing, including the empty ones, so a later round can derive
        its removal candidates without state from an earlier round.

        Before each PROPFIND starts, on_progress is called inside the request
        task, immediately before the API request, with the collection about to
        be listed, its 1-based index in the listing sequence and the number of
        requests known so far.

        Args:
            on_progress (Callable[[ListProgress], None]): Called once before
                each collection listing starts. Defaults to None

        Returns:
            ObjectListing: The objects, the collections and the Date of the
                first answer

        Raises:
            BucketNotFound: If the base collection itself does not exist
            ObjectNotFound: If a subcollection vanished during the walk
            Pan123WebDavError: If a collection fails to list or its answer does
                not parse
        """
        objects = {}
        folders = set()
        server_date = None
        base_date = None
        root_missing = False
        # one fetch per effective propfind place; the limiters of the API hold
        # the real bound when another request type is sharing the channel
        workers = self.limiter.get_concurrency('propfind')
        limiter = trio.CapacityLimiter(workers)
        requests = itertools.count(1)
        discovered = 1

        async def process_dir(folder, nursery, task_status=trio.TASK_STATUS_IGNORED):
            """
            List one collection and mount its subcollections on the nursery.

            Args:
                folder (str): Relative collection key, '' for the workspace
                nursery (trio.Nursery): Shared nursery of the walk
                task_status (TaskStatus): Startup status of nursery.start(),
                    so the parent mounts subcollections in sorted order
            """
            nonlocal server_date, base_date, root_missing, discovered
            key = self._folder_key(folder)
            describe = self._folder_describe(folder)
            # only the request holds a limiter place; parsing and mounting
            # children happen after the place is released, so a parent never
            # blocks a descendant and the walk cannot deadlock
            async with limiter:
                index = next(requests)
                if on_progress is not None:
                    on_progress(ListProgress(key=folder, index=index, total=discovered))
                task_status.started()
                try:
                    result = await self.api.propfind(key, 1, collection=True)
                except Pan123WebDavError as e:
                    if e.status != 404:
                        raise
                    result = None
            if result is None:
                if folder:
                    raise ObjectNotFound(f'Object "{describe}" does not exist')
                # the workspace collection has not been created yet: an empty
                # workspace, unless the base collection itself is missing
                base_result = await self._check_base_collection()
                base_date = base_result.server_date
                root_missing = True
                return
            if not folder:
                server_date = result.server_date if result.server_date else time.time()
            children = sorted(self._collect_entries(folder, result, objects))
            folders.update(children)
            discovered += len(children)
            for child in children:
                await nursery.start(process_dir, child, nursery)

        try:
            async with trio.open_nursery() as nursery:
                await nursery.start(process_dir, '', nursery)
        except BaseExceptionGroup as group:
            raise _first_failure(group) from None
        if root_missing:
            return ObjectListing(
                objects={},
                server_date=base_date if base_date else time.time(),
            )
        return ObjectListing(
            objects=objects,
            server_date=server_date if server_date is not None else time.time(),
            folders=sorted(folders),
        )

    def _collect_entries(self, folder, result, objects):
        """
        Record the files of one PROPFIND answer and collect its subcollections.

        Args:
            folder (str): Relative folder key, '' for the workspace root
            result (DavPropfind): Parsed multistatus answer of the folder
            objects (dict): Relative key -> ObjectInfo of the listing being built

        Returns:
            list[str]: Relative keys of the subcollections in the answer
        """
        self._mark_known_dir_tree(self._folder_key(folder))
        root_decoded = self._decoded_collection_path(folder)
        children = []
        for entry in result.entries:
            relative = relative_from_href(entry.href, root_decoded)
            if relative is None:
                continue
            item_key = f'{folder}/{relative}' if folder else relative
            if entry.collection:
                children.append(item_key)
                self._mark_known_dir_tree(self.prefix + item_key)
                continue
            objects[item_key] = ObjectInfo(
                size=entry.size,
                last_modified=entry.last_modified,
            )
        return children

    async def get(self, relative):
        """
        Read one object, following the redirect to the signed CDN address.

        The API follows the redirect without sending the WebDAV credential to
        another host. A missing key raises ObjectNotFound; an empty object is
        returned as b''.

        Args:
            relative (str): Relative key of the object

        Returns:
            bytes: Content of the object

        Raises:
            ObjectNotFound: If the object does not exist
            Pan123WebDavError: If the read fails
        """
        key = self._object_key(relative)
        describe = self._describe(relative)
        try:
            return await self.api.get(key)
        except Pan123WebDavError as e:
            if e.status == 404:
                raise ObjectNotFound(f'Object "{describe}" does not exist') from None
            raise

    async def verify(self, relative, md5, info, on_progress=None):
        """
        Prove that the stored bytes of one object are the content with this MD5.

        An answer that already carries a content MD5 is compared directly and
        costs no request. Otherwise the server MD5 of the stored bytes is read
        from the 302 Location of a single GET, without a PROPFIND and without
        reading one byte of the body, so the cost does not depend on the size
        of the object.

        Args:
            relative (str): Relative key of the object
            md5 (str): Lowercase hex MD5 of the local file
            info (ObjectInfo): What the mirror reported about the key, e.g. the
                entry of a listing
            on_progress (Callable[[], None]): Called once right before the
                digest GET request is sent, after the get limiter is acquired;
                not called when the answer carries the MD5 already. Defaults to
                None

        Returns:
            bool: True when the stored bytes have this MD5, False when the
                server reports another content

        Raises:
            ObjectNotFound: If the object does not exist
            Pan123WebDavError: If a request fails or the digest is unavailable
        """
        expected = md5.lower()
        if info is not None and info.md5:
            return info.md5 == expected
        checksum = await self._digest(relative, on_progress=on_progress)
        return checksum == expected

    async def verify_cdn(self, relative, info):
        """
        Read back one object through the public direct link and return its MD5.

        The direct link serves only the body: the bytes are streamed into a
        local MD5 bounded by readback_max_bytes and checked against the size
        the listing reported. verify_many() chooses the channel per object;
        put() and verify() never call this method because a recently
        overwritten key can still serve stale bytes from the CDN.

        Args:
            relative (str): Relative key of the object
            info (ObjectInfo): What the mirror reported about the key

        Returns:
            str: Lowercase hex MD5 of the stored bytes read back

        Raises:
            ValueError: If the key is not a plain relative path
            CdnVerifyUnavailable: If the channel is not configured or cannot
                give an answer right now (403 code 1023, timeout, size or
                length mismatch, 416 of an empty object, another status)
        """
        describe = self._describe(relative)
        key = self._object_key(relative)
        if self.cdn_api is None:
            raise CdnVerifyUnavailable(
                f'CDN readback is not configured for "{describe}"')
        try:
            return await self.cdn_api.md5(
                key, max_bytes=self.readback_max_bytes,
                expected_size=info.size if info is not None else None)
        except Pan123CdnError as e:
            raise CdnVerifyUnavailable(
                f'CDN readback of "{describe}" is unavailable: {e}') from None

    async def verify_many(self, requests, on_progress=None):
        """
        Prove a batch of stored objects over both channels at once.

        The complete candidate list comes from the listing and is sorted by the
        size the server reported. Two semaphores hold the free slots of the
        channels; a task that finishes releases its own slot and synchronously
        refills before it yields control: as long as WebDAV has an idle slot
        the next largest pending object goes to WebDAV, and only when every
        WebDAV slot is busy does the public direct link take the smallest
        eligible key (size at most readback_max_bytes and a key free of '%' and
        '#'). The WebDAV digest proof is free while the direct-link read-back
        is billed, so this rule holds for the whole batch, not only for its
        first round, and never depends on the order trio schedules tasks. A
        direct-link failure that gives no answer falls back to the WebDAV
        digest in the same task; consecutive failures open the breaker for the
        rest of the batch, after which every remaining object uses WebDAV.

        Args:
            requests (Iterable[VerifyRequest]): The objects to prove
            on_progress (Callable[[VerifyProgress], None]): Called once right
                before each proof request starts, when the request is admitted
                to its channel and handed to a worker; None when the caller
                needs no progress. Defaults to None

        Yields:
            VerifyResult: The stored MD5 of each request, in completion order;
                '' when the object vanished since the listing; via is 'cdn'
                when the direct link proved it and 'webdav' otherwise (the
                digest channel or a direct-link fallback)

        Raises:
            ValueError: If a request names a key the store cannot use
            StoreError: If a WebDAV proof fails and aborts the batch
            IncompleteStore: If the store cannot prove an object

        Note:
            The generator owns background worker tasks; consume it to the end,
            or close it with aclose() in the same task (e.g. in a try/finally),
            so the workers are cancelled cleanly
        """
        requests = list(requests)
        if not requests:
            return

        queue = VerifyQueue(
            requests,
            self.readback_max_bytes if self.cdn_api is not None else 0)
        state = BatchState()
        # the WebDAV digest shares the channel-wide limit with every other
        # operation: a slot only counts when both limits admit a request
        webdav_slots = self.limiter.get_concurrency('get')
        cdn_slots = 0
        if self.cdn_api is not None and self.readback_max_bytes > 0:
            cdn_slots = self.cdn_api.default_concurrency

        async def digest_or_missing(relative):
            """
            Read the server digest of one object, an absent key is ''.

            Args:
                relative (str): Relative key of the object

            Returns:
                str: Lowercase hex MD5, '' when the key does not exist
            """
            try:
                return await self._digest(relative)
            except ObjectNotFound:
                return ''

        # one slot per request, so a task never waits for the consumer to take
        # the result it just produced; each channel holds its free slots in a
        # semaphore, so a task that finishes releases its own slot and refills
        results_tx, results_rx = trio.open_memory_channel(len(requests))
        webdav_free = trio.Semaphore(webdav_slots, max_value=webdav_slots)
        cdn_free = trio.Semaphore(cdn_slots, max_value=cdn_slots)

        async def webdav_task(request):
            """
            Prove one request through the WebDAV 302 digest.

            Args:
                request (VerifyRequest): The request to prove
            """
            try:
                md5 = await digest_or_missing(request.relative)
                state.digest_files += 1
                await results_tx.send(VerifyResult(
                    relative=request.relative, md5=md5, via='webdav'))
            finally:
                webdav_free.release()
            refill()

        async def cdn_task(request):
            """
            Prove one request through the public direct link.

            A channel that cannot give an answer falls back to the WebDAV
            digest right here; consecutive failures open the breaker.

            Args:
                request (VerifyRequest): The request to prove
            """
            try:
                try:
                    md5 = await self.verify_cdn(request.relative, request.info)
                except CdnVerifyUnavailable as e:
                    state.consecutive_failures += 1
                    state.fallback_count += 1
                    state.last_failure = str(e)
                    if (state.consecutive_failures >= self.READBACK_FAILURE_LIMIT
                            and not state.circuit_open):
                        state.circuit_open = True
                        logger.warning(
                            f'CDN readback disabled for this batch after '
                            f'{state.consecutive_failures} consecutive failures; '
                            f'{state.fallback_count} object(s) fell back to the '
                            f'WebDAV digest: {state.last_failure}')
                    # fall back to the server digest in this task
                    md5 = await digest_or_missing(request.relative)
                    state.digest_files += 1
                    via = 'webdav'
                else:
                    state.consecutive_failures = 0
                    state.readback_files += 1
                    state.readback_bytes += request.info.size
                    via = 'cdn'
                await results_tx.send(VerifyResult(
                    relative=request.relative, md5=md5, via=via))
            finally:
                cdn_free.release()
            refill()

        def fill():
            """
            Hand out as many requests as the free slots admit.

            WebDAV is filled first from the largest end; the direct link only
            receives requests while every WebDAV slot is busy and its breaker
            is closed.
            """
            while True:
                try:
                    webdav_free.acquire_nowait()
                except trio.WouldBlock:
                    break
                request = queue.get_webdav()
                if request is None:
                    webdav_free.release()
                    return
                if on_progress is not None:
                    on_progress(VerifyProgress(relative=request.relative))
                workers.start_soon(webdav_task, request)
            if state.circuit_open:
                return
            while True:
                try:
                    cdn_free.acquire_nowait()
                except trio.WouldBlock:
                    return
                request = queue.get_cdn()
                if request is None:
                    cdn_free.release()
                    return
                if on_progress is not None:
                    on_progress(VerifyProgress(relative=request.relative))
                workers.start_soon(cdn_task, request)

        def refill():
            """Fill the freed slots, closing the results once the batch is done."""
            fill()
            if webdav_free.value == webdav_slots and cdn_free.value == cdn_slots:
                results_tx.close()

        try:
            async with trio.open_nursery() as workers:
                fill()
                async with results_rx:
                    async for result in results_rx:
                        yield result
        except BaseExceptionGroup as group:
            raise _first_failure(group) from None
        # let the consumer handle the buffered results before the summary line,
        # so the log keeps the decisions above their batch summary
        await trio.lowlevel.checkpoint()
        logger.info(
            f'readback: {state.readback_files} files, '
            f'{state.readback_bytes / (1 << 20):.1f} MiB; '
            f'digest: {state.digest_files} files')

    async def put(
            self, relative, file, size, md5, content_type=None, cache_control=None,
            on_progress=None):
        """
        Write one object and prove the stored bytes, re-uploading on mismatch.

        One write cycle is the composition of two API operations:

        1. create the missing parent collections with MKCOL, then upload the
           file with a single PUT;
        2. read the server MD5 of the stored bytes and compare it with the MD5
           of the local file; when they match, read the PROPFIND metadata and
           return it.

        A digest that does not match (or an object that vanished right after
        the upload, or a size that differs from the sent size) repeats the
        whole cycle, up to VERIFY_ATTEMPTS uploads. The stored object is never
        deleted on a mismatch: the next upload replaces it, and when all
        attempts fail the error names both digests and leaves the object in
        place for the next run to resolve.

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
                first upload request of this call is sent, after directory
                preparation and the upload limiter are acquired, before the
                local file is opened; retries and re-upload cycles do not call
                it again. Defaults to None

        Returns:
            ObjectInfo: Size, ETag, Last-Modified and the server MD5 of the
                written object

        Raises:
            Pan123WebDavError: If the write fails, the local file does not have
                the declared size, or every verification attempt differed
        """
        key = self._object_key(relative)
        describe = self._describe(relative)
        if size < 0:
            raise Pan123WebDavError(f'Size of "{describe}" is negative: {size}')
        if not isinstance(md5, str) or not MD5_VALUE.match(md5):
            raise Pan123WebDavError(f'MD5 of "{describe}" is not a hex string: "{md5}"')
        expected_md5 = md5.lower()
        upload_started = False

        def report_upload():
            nonlocal upload_started
            if upload_started:
                return
            upload_started = True
            if on_progress is not None:
                on_progress()

        last_reason = ''
        for attempt in range(1, self.VERIFY_ATTEMPTS + 1):
            await self._ensure_dirs(relative)
            await self.api.upload(
                key, file, size, expected_md5,
                content_type=content_type, cache_control=cache_control,
                on_progress=report_upload)
            try:
                server_md5 = await self._digest(relative)
            except ObjectNotFound as e:
                last_reason = str(e)
            else:
                if server_md5 != expected_md5:
                    last_reason = (
                        f'Digest of "{describe}" after PUT is {server_md5}, expected '
                        f'{expected_md5} ({size} bytes were sent): the stored bytes differ '
                        f'from the local file')
                else:
                    try:
                        info = await self._propfind_info(relative)
                    except ObjectNotFound as e:
                        last_reason = str(e)
                    else:
                        if info.size == size:
                            return ObjectInfo(
                                size=info.size,
                                last_modified=info.last_modified,
                                md5=server_md5,
                            )
                        last_reason = (
                            f'Size of "{describe}" after PUT is {info.size}, expected {size}')
            if attempt < self.VERIFY_ATTEMPTS:
                logger.warning(
                    f'{last_reason}; uploading "{describe}" again '
                    f'(attempt {attempt}/{self.VERIFY_ATTEMPTS})')
        raise Pan123WebDavError(
            f'{last_reason} (after {self.VERIFY_ATTEMPTS} upload attempts)')

    async def delete(self, relative, on_progress=None):
        """
        Delete one object, idempotently.

        The API DELETE answers 200/204 and raises the 404 of a missing key; the
        store treats a 404 as success, so a cleanup run that deletes the same
        key twice or a key removed by another run is idempotent. On 123pan both
        a GET and a PROPFIND of a deleted key can still report it for about a
        second after the delete (measured).

        Args:
            relative (str): Relative key of the object
            on_progress (Callable[[], None]): Called once right before the first
                DELETE request is sent, after the delete limiter is acquired.
                Defaults to None

        Raises:
            Pan123WebDavError: If the delete fails for another reason
        """
        key = self._object_key(relative)
        try:
            await self.api.delete(key, on_progress=on_progress)
        except Pan123WebDavError as e:
            if e.status == 404:
                return
            raise

    async def remove_dirs(self, relatives, on_progress=None):
        """
        Remove the given collections that are now empty.

        DELETE of a collection is recursive on 123pan: the server removes every
        child along with the collection. Each candidate is therefore confirmed
        with PROPFIND Depth: 1 first and removed only when the answer holds the
        collection itself and nothing else. A collection that still holds an
        object, or cannot be checked, is left as it is. A failure is logged as
        a warning and does not stop the remaining candidates: an empty
        collection that survives is cosmetic, not a failed publication.

        Collections of different trees are handled concurrently up to the
        effective PROPFIND and DELETE limits of the channel; a candidate waits
        only for the candidates below it through a nested nursery, so a child
        removed by this call is recorded before its parent is examined without
        stalling an unrelated tree.

        Args:
            relatives (Iterable[str]): Relative folder keys, depth first (a
                folder before its parent)
            on_progress (Callable[[str], None]): Called once with the relative
                key of each candidate right before its check and delete start,
                after the removal slot is acquired. Defaults to None
        """
        candidates = list(dict.fromkeys(relatives))
        if not candidates:
            return
        # one worker per effective request place of both requests of a folder:
        # the limiters of the API still bound the real requests when another
        # operation of the channel is sharing it
        workers = min(
            self.limiter.get_concurrency('propfind'),
            self.limiter.get_concurrency('delete'),
        )
        limiter = trio.CapacityLimiter(workers)
        removed_paths = set()
        children, roots = build_forest(candidates)

        async def remove_one(folder):
            """
            Confirm and remove one candidate, logging its failure.

            Args:
                folder (str): Relative folder key
            """
            async with limiter:
                if on_progress is not None:
                    on_progress(folder)
                try:
                    await self._remove_empty_dir(folder, removed_paths)
                except StoreError as e:
                    logger.warning(
                        f'Cannot remove WebDAV collection '
                        f'"{self._folder_describe(folder)}": {e}')

        async def remove_tree(folder):
            """
            Remove one candidate after the candidates below it finished.

            The children run in a nursery owned by their parent, so leaving
            the nursery is the barrier that proves the subtree is done.

            Args:
                folder (str): Relative folder key
            """
            if children[folder]:
                async with trio.open_nursery() as nursery:
                    for child in children[folder]:
                        nursery.start_soon(remove_tree, child)
            await remove_one(folder)

        try:
            if len(roots) == 1:
                await remove_tree(roots[0])
            else:
                async with trio.open_nursery() as nursery:
                    for root in roots:
                        nursery.start_soon(remove_tree, root)
        except BaseExceptionGroup as group:
            raise _first_failure(group) from None

    async def aclose(self):
        """
        Close the API clients of this store when the store created them.
        """
        try:
            await self.api.aclose()
        finally:
            if self.cdn_api is not None:
                await self.cdn_api.aclose()

    # ------------------------------------------------------------------
    # keys and paths of the workspace
    # ------------------------------------------------------------------

    def _describe(self, relative):
        """
        Name an object of this store in a message.

        Args:
            relative (str): Relative key of the object

        Returns:
            str: Key with the prefix, e.g. 'pack/Author_Repo/latest.pack'
        """
        return self.prefix + relative

    def _folder_key(self, folder):
        """
        The full key of a collection relative to the base URL.

        Args:
            folder (str): Relative folder key, '' for the workspace collection

        Returns:
            str: Full key without a trailing slash
        """
        if folder:
            validate_relative(folder)
            return self.prefix + folder
        return self.prefix.rstrip('/')

    def _folder_describe(self, folder):
        """
        Name a collection of this store in a message.

        Args:
            folder (str): Relative folder key, '' for the workspace collection

        Returns:
            str: Full key, or the base URL when the store is the base itself
        """
        key = self._folder_key(folder)
        return key or self.base_url

    def _object_key(self, relative):
        """
        The full key of an object of this store.

        Args:
            relative (str): Relative key of the object

        Returns:
            str: Prefix and key, e.g. 'Author_Repo/v1/latest.pack'

        Raises:
            ValueError: If the key is not a plain relative path
        """
        validate_relative(relative)
        return self.prefix + relative

    def _decoded_collection_path(self, folder):
        """
        The decoded path of a collection, for matching PROPFIND hrefs.

        Args:
            folder (str): Relative folder key, '' for the workspace collection

        Returns:
            str: Decoded path, e.g. '/webdav/tests/foo/v1/'
        """
        return self.api.decoded_path(self._folder_key(folder), collection=True)

    def _decoded_object_path(self, relative):
        """
        The decoded path of an object, for matching PROPFIND hrefs.

        Args:
            relative (str): Relative key of the object

        Returns:
            str: Decoded path
        """
        return self.api.decoded_path(self._object_key(relative))

    # ------------------------------------------------------------------
    # PROPFIND / digest helpers
    # ------------------------------------------------------------------

    async def _check_base_collection(self):
        """
        Confirm that the base collection of the store exists.

        Returns:
            DavPropfind: The answer of the base collection

        Raises:
            BucketNotFound: If the base collection does not exist
            Pan123WebDavError: If the request fails for another reason
        """
        try:
            return await self.api.propfind('', 0, collection=True)
        except Pan123WebDavError as e:
            if e.status == 404:
                raise BucketNotFound(
                    f'WebDAV collection "{self.base_url}" does not exist: check the '
                    f'BaseUrl of the remote') from None
            raise

    async def _propfind_info(self, relative):
        """
        Read the metadata of one object with PROPFIND Depth: 0.

        Args:
            relative (str): Relative key of the object

        Returns:
            ObjectInfo: Size and Last-Modified, md5 empty

        Raises:
            ObjectNotFound: If the key does not exist
            Pan123WebDavError: If the answer is broken or the key is a
                collection
        """
        describe = self._describe(relative)
        key = self._object_key(relative)
        try:
            result = await self.api.propfind(key, 0, collection=False)
        except Pan123WebDavError as e:
            if e.status == 404:
                raise ObjectNotFound(f'Object "{describe}" does not exist') from None
            raise
        expected = normalize_decoded_path(self.api.decoded_path(key))
        for entry in result.entries:
            if entry.href != expected:
                continue
            if entry.collection:
                raise Pan123WebDavError(f'"{describe}" is a collection, not an object')
            return ObjectInfo(
                size=entry.size,
                last_modified=entry.last_modified,
            )
        raise Pan123WebDavError(
            f'PROPFIND of "{describe}" returned no entry for the requested key')

    async def _digest(self, relative, on_progress=None):
        """
        Read the server MD5 of a stored object without downloading it.

        Args:
            relative (str): Relative key of the object
            on_progress (Callable[[], None]): Passed to the digest request.
                Defaults to None

        Returns:
            str: Lowercase hex MD5 reported by the server

        Raises:
            ObjectNotFound: If the object does not exist
            IncompleteStore: If the server answers directly without a digest
            Pan123WebDavError: If the request fails or the digest is unavailable
        """
        describe = self._describe(relative)
        try:
            return await self.api.digest(
                self._object_key(relative), on_progress=on_progress)
        except DigestUnavailable as e:
            # imported lazily: the store package does not depend on the publish
            # flow at import time
            from alasio.deploy_dev.pack_server.publish.common import IncompleteStore
            raise IncompleteStore(str(e)) from None
        except Pan123WebDavError as e:
            if e.status == 404:
                raise ObjectNotFound(f'Object "{describe}" does not exist') from None
            raise

    # ------------------------------------------------------------------
    # collections
    # ------------------------------------------------------------------

    def _mark_known_dir_tree(self, key):
        """
        Record a collection and its parents as existing.

        Args:
            key (str): Full key of a collection, without a trailing slash
        """
        key = (key or '').strip('/')
        if not key:
            return
        current = ''
        for part in key.split('/'):
            current = f'{current}/{part}' if current else part
            self._known_dirs.add(current)

    def _forget_known_dir(self, folder):
        """
        Remove a collection from the known collections after deleting it.

        Args:
            folder (str): Relative folder key
        """
        key = self._folder_key(folder)
        if not key:
            return
        self._known_dirs.discard(key)
        prefix = key + '/'
        for known in list(self._known_dirs):
            if known.startswith(prefix):
                self._known_dirs.discard(known)

    async def _ensure_dirs(self, relative):
        """
        Create every parent collection of an object that is not known to exist.

        MKCOL is issued top down, one segment at a time: 123pan answers 409 for
        a missing parent and a PUT only creates the last missing level, so the
        chain cannot be left to the PUT. Concurrent callers share one MKCOL per
        collection: the creator holds the lock of the collection and the others
        re-check the known collections after they acquire it, so hundreds of
        concurrent puts into a new workspace issue one MKCOL per collection
        instead of racing on the same one.

        Args:
            relative (str): Relative key of the object about to be written

        Raises:
            BucketNotFound: If the base collection itself cannot be created
            Pan123WebDavError: If another MKCOL fails
        """
        key = self._object_key(relative)
        parts = key.split('/')[:-1]
        current = ''
        for index, part in enumerate(parts):
            current = f'{current}/{part}' if current else part
            if current in self._known_dirs:
                continue
            await self._create_dir(current, base_segment=index == 0)

    async def _create_dir(self, key, base_segment=False):
        """
        Create one collection once among concurrent callers.

        Args:
            key (str): Full key of the collection, without a trailing slash
            base_segment (bool): The collection is the first segment below the
                base URL. Defaults to False

        Raises:
            BucketNotFound: If the base collection cannot be created
            Pan123WebDavError: If MKCOL fails
        """
        lock = self._dir_locks.get(key)
        if lock is None:
            lock = self._dir_locks[key] = trio.Lock()
        async with lock:
            if key in self._known_dirs:
                return
            await self._mkcol(key, base_segment=base_segment)
            self._known_dirs.add(key)

    async def _mkcol(self, key, base_segment=False):
        """
        Create one collection with MKCOL.

        123pan answers 201 for a collection that already exists and 405 on
        servers that follow the standard; both mean the collection exists after
        the call. A 404 or 409 on the first segment means the base URL itself
        does not name a reachable collection, which is a configuration error,
        not a missing workspace.

        Args:
            key (str): Full key of the collection, without a trailing slash
            base_segment (bool): The collection is the first segment below the
                base URL. Defaults to False

        Raises:
            BucketNotFound: If the base collection cannot be created
            Pan123WebDavError: If MKCOL fails
        """
        try:
            return await self.api.mkcol(key)
        except Pan123WebDavError as e:
            if e.status in (404, 409) and base_segment:
                raise BucketNotFound(
                    f'WebDAV collection "{self.base_url}" cannot hold the workspace '
                    f'({e}): check the BaseUrl of the remote') from None
            raise

    async def _remove_empty_dir(self, folder, removed_paths=None):
        """
        Confirm and remove one empty collection.

        A collection removed a moment ago may stay visible in the listing of
        its parent for a second or two. The decoded path of every collection
        removed by this call is therefore passed in and ignored when it shows
        up again as a child entry of its parent, so a whole empty tree can be
        removed in one walk instead of leaving its parents for a crossing that
        will never list them again.

        Args:
            folder (str): Relative folder key
            removed_paths (set): Normalized decoded paths removed earlier in
                this call. Defaults to None

        Raises:
            Pan123WebDavError: If the check or the delete fails
        """
        removed_paths = removed_paths if removed_paths is not None else set()
        describe = self._folder_describe(folder)
        key = self._folder_key(folder)
        try:
            result = await self.api.propfind(key, 1, collection=True)
        except Pan123WebDavError as e:
            if e.status == 404:
                return
            raise
        entries = result.entries
        expected = normalize_decoded_path(self._decoded_collection_path(folder))
        if not any(entry.href == expected for entry in entries):
            # without the collection's own entry the answer cannot show that
            # it is empty; deleting on that answer could recurse into objects
            logger.debug(
                f'WebDAV collection "{describe}" was not confirmed empty, keeping it')
            return
        others = [
            entry for entry in entries
            if entry.href != expected and entry.href not in removed_paths
        ]
        if others:
            logger.debug(
                f'WebDAV collection "{describe}" holds other entries, keeping it')
            return
        try:
            await self.api.delete(key, collection=True)
        except Pan123WebDavError as e:
            if e.status != 404:
                raise
        self._forget_known_dir(folder)
        removed_paths.add(expected)
