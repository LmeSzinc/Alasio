"""
The 123pan WebDAV store: the ObjectStore interface composed from the API layer.

This module does no HTTP of its own: every WebDAV request is one method call of
Pan123WebDavApi (api.py). The store layer binds the API to a workspace prefix
and composes the API operations into the verbs of ObjectStore:

- list() walks the collections with PROPFIND Depth 1 and filters the entries
  to the workspace; a workspace that does not exist yet is an empty listing
  (the base collection is checked to tell it from an unreachable BaseUrl);
- stat() and head() read one object with PROPFIND Depth 0, and head() adds the
  content digest read from the API;
- put() is the composition of upload and verification: the API uploads the
  file, the API digest reads the MD5 of the stored bytes, and a digest that
  differs from the local MD5 uploads the file again, up to VERIFY_ATTEMPTS;
  missing parent collections are created with MKCOL before the upload;
- get() reads the object through the API redirect, map a 404 to ObjectNotFound;
- delete() maps the 404 of the API to a success (idempotent delete);
- remove_dirs() confirms each candidate is empty with PROPFIND Depth 1 before
  calling DELETE, because DELETE of a collection is recursive on 123pan.

Errors of the API are translated to the errors of the store layer:
Pan123WebDavError carries the status of the answer, a 404 of an object is
ObjectNotFound, a missing base collection is BucketNotFound, and a server that
stops reporting a digest raises IncompleteStore.
"""

import time

from alasio.deploy_dev.store import (
    BucketNotFound, Capabilities, ObjectInfo, ObjectListing, ObjectNotFound, ObjectStore, StoreError
)
from alasio.deploy_dev.store.pan123webdav.api import (
    DEFAULT_TIMEOUT, DigestUnavailable, Pan123WebDavApi, Pan123WebDavError
)
from alasio.deploy_dev.store.pan123webdav.utils import (
    MD5_VALUE, normalize_decoded_path, normalize_prefix, relative_from_href, validate_relative
)
from alasio.logger import logger


class Pan123WebDavStore(ObjectStore):
    """
    The objects of one WebDAV collection, read and written through WebDAV.

    The instance is bound to `prefix`; every key it takes and returns is
    relative to it. The API layer (self.api) speaks the WebDAV operations of
    123pan; the methods here aggregate those operations into the ObjectStore
    interface, including the upload -> verify -> re-upload cycle of put().

    Attributes:
        api (Pan123WebDavApi): The API client bound to the base URL
        prefix (str): Collection prefix the store is bound to, '' for the base
            collection itself
    """

    CAPABILITIES = Capabilities(
        etag_md5=False,
        head_checksum=True,
        dirs=True,
    )

    # how many times put() uploads the file when the stored digest does not
    # prove the local content: the upload and the verification form one write
    # cycle, and a failed proof repeats the cycle until this bound
    VERIFY_ATTEMPTS = 3

    def __init__(
            self, base_url, username, password, prefix='', client=None, timeout=DEFAULT_TIMEOUT,
            concurrency=None):
        """
        Args:
            base_url (str): Base URL of the WebDAV collection, e.g.
                'https://webdav.123pan.cn/webdav'
            username (str): Basic auth username, never rendered
            password (str): Basic auth password, never rendered
            prefix (str): Collection prefix the store is bound to, e.g.
                'Author_Repo_master'. Defaults to ''
            client (AsyncHttpClient | httpx2.AsyncClient): Injected client, the
                API sends its requests with it and never closes it. Defaults to
                None: the client is created on the first request
            timeout (float): Read/write timeout of one request in seconds.
                Defaults to DEFAULT_TIMEOUT
            concurrency (dict): Overrides of the per-operation in-flight limits,
                operation name -> int at least 1; see Pan123WebDavApi. Defaults
                to None: DEFAULT_CONCURRENCY

        Raises:
            ValueError: If the base URL, the prefix, the username, the timeout
                or the concurrency is not usable
        """
        self.api = Pan123WebDavApi(
            base_url, username, password, client=client, timeout=timeout,
            concurrency=concurrency)
        self.prefix = normalize_prefix(prefix)
        # collections already known to exist, as full keys relative to the base
        # URL (e.g. 'pack/Author_Repo/v1'). MKCOL is idempotent on 123pan, but a
        # run of hundreds of PUTs must not spend one request per parent on
        # every object
        self._known_dirs = set()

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

    # ------------------------------------------------------------------
    # the verbs of ObjectStore
    # ------------------------------------------------------------------

    async def list(self):
        """
        Every object under the prefix of this store.

        The walk starts at the workspace collection and lists each collection
        with PROPFIND Depth: 1. A Depth: infinity listing is avoided on
        purpose: its truncation on a workspace of thousands of objects has not
        been established, while one Depth: 1 per collection reports every entry.
        A workspace collection that does not exist yet is the first
        publication: the base collection is checked, and the listing is empty
        when it exists.

        Returns:
            ObjectListing: The objects and the Date of the first answer

        Raises:
            BucketNotFound: If the base collection itself does not exist
            Pan123WebDavError: If a collection fails to list or its answer does
                not parse
        """
        objects = {}
        server_date = None
        pending = ['']
        while pending:
            folder = pending.pop()
            describe = self._folder_describe(folder)
            key = self._folder_key(folder)
            try:
                result = await self.api.propfind(key, 1, collection=True)
            except Pan123WebDavError as e:
                if e.status != 404:
                    raise
                if folder:
                    raise ObjectNotFound(f'Object "{describe}" does not exist') from None
                # the workspace collection has not been created yet: an empty
                # workspace, unless the base collection itself is missing
                base_result = await self._check_base_collection()
                if server_date is None:
                    server_date = base_result.server_date if base_result.server_date else time.time()
                return ObjectListing(objects={}, server_date=server_date)
            if server_date is None:
                server_date = result.server_date if result.server_date else time.time()
            self._mark_known_dir_tree(key)
            root_decoded = self._decoded_collection_path(folder)
            for entry in result.entries:
                relative = relative_from_href(entry.href, root_decoded)
                if relative is None:
                    continue
                item_key = f'{folder}/{relative}' if folder else relative
                if entry.collection:
                    pending.append(item_key)
                    self._mark_known_dir_tree(self.prefix + item_key)
                    continue
                objects[item_key] = ObjectInfo(
                    size=entry.size,
                    etag=entry.etag,
                    last_modified=entry.last_modified,
                )
        return ObjectListing(
            objects=objects,
            server_date=server_date if server_date is not None else time.time(),
        )

    async def stat(self, relatives):
        """
        The info of exactly these objects, one PROPFIND per key.

        No content digest is read: the listing and stat() report what the
        server knows for free, which on WebDAV does not include a digest. A
        key that does not exist is absent from the result.

        Args:
            relatives (Iterable[str]): Relative keys to look up

        Returns:
            Dict[str, ObjectInfo]: The info of the keys that exist

        Raises:
            Pan123WebDavError: If a lookup fails
        """
        infos = {}
        for relative in relatives:
            try:
                infos[relative] = await self._propfind_info(relative)
            except ObjectNotFound:
                continue
        return infos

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

    async def head(self, relative):
        """
        Read the metadata of one object and the digest of its stored bytes.

        PROPFIND Depth: 0 answers the size, the ETag and the modification time;
        the API digest read answers the MD5 of the stored content from the 302
        Location. No body is read, so the cost of the digest does not depend on
        the size of the object.

        Args:
            relative (str): Relative key of the object

        Returns:
            ObjectInfo: Size, ETag, Last-Modified and the server MD5

        Raises:
            ObjectNotFound: If the object does not exist
            Pan123WebDavError: If a request fails or the digest is unavailable
        """
        info = await self._propfind_info(relative)
        checksum = await self._digest(relative)
        return ObjectInfo(
            size=info.size,
            etag=info.etag,
            last_modified=info.last_modified,
            checksum=checksum,
        )

    async def put(self, relative, file, size, md5, content_type=None, cache_control=None):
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
        last_reason = ''
        for attempt in range(1, self.VERIFY_ATTEMPTS + 1):
            await self._ensure_dirs(relative)
            await self.api.upload(
                key, file, size, expected_md5,
                content_type=content_type, cache_control=cache_control)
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
                                etag=info.etag,
                                last_modified=info.last_modified,
                                checksum=server_md5,
                            )
                        last_reason = (
                            f'Size of "{describe}" after PUT is {info.size}, expected {size}')
            if attempt < self.VERIFY_ATTEMPTS:
                logger.warning(
                    f'{last_reason}; uploading "{describe}" again '
                    f'(attempt {attempt}/{self.VERIFY_ATTEMPTS})')
        raise Pan123WebDavError(
            f'{last_reason} (after {self.VERIFY_ATTEMPTS} upload attempts)')

    async def delete(self, relative):
        """
        Delete one object, idempotently.

        The API DELETE answers 200/204 and raises the 404 of a missing key; the
        store treats a 404 as success, so a cleanup run that deletes the same
        key twice or a key removed by another run is idempotent. On 123pan both
        a GET and a PROPFIND of a deleted key can still report it for about a
        second after the delete (measured).

        Args:
            relative (str): Relative key of the object

        Raises:
            Pan123WebDavError: If the delete fails for another reason
        """
        key = self._object_key(relative)
        try:
            await self.api.delete(key)
        except Pan123WebDavError as e:
            if e.status == 404:
                return
            raise

    async def remove_dirs(self, relatives):
        """
        Remove the given collections that are now empty.

        DELETE of a collection is recursive on 123pan: the server removes every
        child along with the collection. Each candidate is therefore confirmed
        with PROPFIND Depth: 1 first and removed only when the answer holds the
        collection itself and nothing else. A collection that still holds an
        object, or cannot be checked, is left as it is. A failure is logged as
        a warning and does not stop the remaining candidates: an empty
        collection that survives is cosmetic, not a failed publication.

        Args:
            relatives (Iterable[str]): Relative folder keys, deepest first
        """
        removed_paths = set()
        for folder in relatives:
            try:
                await self._remove_empty_dir(folder, removed_paths)
            except StoreError as e:
                logger.warning(
                    f'Cannot remove WebDAV collection "{self._folder_describe(folder)}": {e}')

    async def aclose(self):
        """
        Close the API client of this store when the store created it.
        """
        await self.api.aclose()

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
            ObjectInfo: Size, ETag and Last-Modified, checksum empty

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
                etag=entry.etag,
                last_modified=entry.last_modified,
            )
        raise Pan123WebDavError(
            f'PROPFIND of "{describe}" returned no entry for the requested key')

    async def _digest(self, relative):
        """
        Read the server MD5 of a stored object without downloading it.

        Args:
            relative (str): Relative key of the object

        Returns:
            str: Lowercase hex MD5 reported by the server

        Raises:
            ObjectNotFound: If the object does not exist
            IncompleteStore: If the server answers directly without a digest
            Pan123WebDavError: If the request fails or the digest is unavailable
        """
        describe = self._describe(relative)
        try:
            return await self.api.digest(self._object_key(relative))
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
        chain cannot be left to the PUT.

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
            await self._mkcol(current, base_segment=index == 0)
            self._known_dirs.add(current)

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
