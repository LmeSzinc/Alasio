"""
The object stores a workspace is mirrored to.

An uploader mirrors the files of a manifest to one or more static hosts and a
cleaner removes what a later generation no longer serves. Neither of them knows
what the host is: both work on the methods of ObjectStore, and the store of a
host implements them. The differences between the hosts that do matter to the
core flow are values of ObjectInfo / Capabilities, not branches of the core
flow:

- the MD5 of the content an answer about an object carries (ObjectInfo.md5):
  a store that receives an answer without one proves the stored bytes with
  verify();
- whether the store has collections that are removed when they are empty
  (dirs).

A capability is a fact the core flow reads. A fact nobody reads does not belong
here: it would be a second description that drifts from the code (a store that
cannot serve a workspace is refused by the driver that builds it, not by a flag).

A store instance is bound to a prefix, the keys it sees are relative to it. The
core flow therefore never builds a key of a physical layout (a bucket prefix, a
base url): only the store joins the two, and a wrong slash cannot move a file
into the workspace next to it.

The core flow reads the mirror with two calls: list() for every object of the
workspace (the snapshot the uploader compares against and the cleaner deletes
from) and verify() to prove one stored object whose answer carries no MD5 of
its content, without downloading it.

Every method is async: a mirror run has dozens of objects in flight, and the
uploader lets trio schedule them instead of holding a thread per transfer. A
store never blocks the event loop on IO of its own: the file of an upload is
read in a worker thread, the requests are awaited.
"""

from typing import Dict, List

import msgspec
import trio

try:
    BaseExceptionGroup
except NameError:  # python 3.8 / 3.9
    from exceptiongroup import BaseExceptionGroup


class StoreError(Exception):
    """
    Raised when an operation of a store fails.

    The message names the object (a workspace-relative key) and what the server
    answered, never a credential. A failure a caller may retry (a transport
    error) is retried inside the store first, so a StoreError is the answer of
    the server after the retries or a configuration the server refuses.
    """


class ObjectNotFound(StoreError):
    """
    Raised when an object a caller reads does not exist.

    A delete of a missing object is not an error: the store returns normally,
    so a cleanup run is idempotent.
    """


class BucketNotFound(StoreError):
    """
    Raised when the container of a store (a bucket, a collection) does not exist.

    A different fact from a missing key: the key is asked for inside a workspace
    that the store itself cannot reach, so no object of it exists and no run
    against it can succeed. It is the configuration of the remote that has to be
    corrected, not the mirror that has to be cleaned or filled, and a caller
    reports it as a config error rather than as a failed request.
    """


class ObjectInfo(msgspec.Struct):
    """
    What a store reports about one object.

    Attributes:
        size (int): Size of the object in bytes, as the server reports it
        last_modified (float): Unix time the object was last written, from the
            clock of the server
        md5 (str): Lowercase hex MD5 of the content when the answer carries
            one (the ETag of a single PUT of COS, or the server digest of a
            check); '' when the answer proves no content digest, e.g. a
            listing of 123pan or a COS object whose ETag is not an MD5
        checksum (str): Digest of the content the server reports besides the
            MD5, in the form the store chose (COS: the decimal CRC64 of
            x-cos-hash-crc64ecma). '' when the server reports none, and for a
            value a listing carries: only an answer about one object (a PUT or
            a HEAD) reports it, and the store reads it in verify()
    """

    size: int
    last_modified: float
    md5: str = ''
    checksum: str = ''


class ObjectListing(msgspec.Struct):
    """
    Every object and collection of a store prefix, plus the clock the server
    answered with.

    A cleaner takes its `now` from server_date and the age of an object from
    last_modified, so both sides of a grace window come from the same clock.
    The clock of the machine that runs the cleanup is not used: a machine whose
    time is a few minutes fast must not delete an object of a generation that is
    still being published.

    A collection outlives the objects it held, so a store with collections
    reports every one of them, empty ones included. Each run derives its
    removal candidates from this snapshot alone, never from a previous run.

    Attributes:
        objects (Dict[str, ObjectInfo]): Object of the prefix by relative key
        server_date (float): Unix time of the Date header of the listing
            response, the clock of the server
        folders (List[str]): Collection of the prefix by relative key, sorted;
            empty for a flat store or a prefix that does not exist yet
    """

    objects: Dict[str, ObjectInfo]
    server_date: float
    folders: List[str] = msgspec.field(default_factory=list)


class VerifyRequest(msgspec.Struct):
    """
    One stored object a caller wants to prove.

    The request carries no local digest: a store proves what is stored and
    reports the MD5 it read, and the caller compares that answer with its
    local file. It also carries no local size: the size of the listing is the
    size of the stored object, which is the quantity a proof channel pays for.

    Attributes:
        relative (str): Relative key of the object
        info (ObjectInfo): What the mirror reported about the key, e.g. the
            entry of a listing
    """

    relative: str
    info: ObjectInfo


class VerifyResult(msgspec.Struct):
    """
    The proof of one VerifyRequest.

    Attributes:
        relative (str): Relative key of the object
        md5 (str): Lowercase hex MD5 of the stored content as the store proved
            it, '' when the object no longer exists or no digest could be
            obtained, so the caller writes the file again
        via (str): Channel that proved the object, 'webdav' or 'cdn'; '' when
            the store proved it from the listing without a channel (the
            default implementation of verify_many())
    """

    relative: str
    md5: str
    via: str = ''


class VerifyProgress(msgspec.Struct):
    """
    One proof request of verify_many(), reported right before it starts.

    A store with several proof channels reports every request through the
    callback of verify_many() when the request is admitted to its channel and
    about to be sent, so a caller can show which objects are in flight while
    the batch runs. The same store proves one object through verify() instead,
    which reports the request through its own on_progress callback.

    Attributes:
        relative (str): Relative key of the object about to be proven
    """

    relative: str


class ListProgress(msgspec.Struct):
    """
    One listing request, reported right before it starts.

    A listing reports every request through the callback of list() immediately
    before the API call of that request, so a caller can show that a request is
    in flight while and after it runs, and a long listing does not stay silent.
    A store that lists its prefix in one request reports that request too.

    Attributes:
        key (str): Relative key of the collection about to be listed, '' for
            the prefix itself (a paginated listing of the prefix reports '' on
            every page)
        index (int): 1-based position of this request in the sequence of the
            listing
        total (int): Number of listing requests known when this request starts;
            at least index and grows when the answer discovers more pages or
            collections
    """

    key: str
    index: int
    total: int


class Capabilities(msgspec.Struct):
    """
    What a store can promise to the core flow.

    A field here is read by the flow, not merely declared: the value changes a
    decision, and every one of them is pinned by a test against the real service
    (tests/deploy_dev/store/cos/test_store_real.py). A fact the flow never reads does
    not belong here - a store that cannot serve a workspace is refused by the
    driver that builds it, not by a flag nobody checks.

    Attributes:
        dirs (bool): The store has collections that outlive their objects, and
            remove_dirs() removes the empty ones
    """

    dirs: bool = False


class ObjectStore:
    """
    The operations a mirror of a workspace needs.

    An instance is bound to one prefix (a workspace of a bucket, a collection of
    a WebDAV server), and every key it takes or returns is relative to it. A
    store owns the client it sends the requests with when it created it:
    aclose() releases it, and an injected client belongs to its caller.

    Every method is a coroutine: the caller runs several transfers at once in
    trio tasks, and the store awaits its requests instead of blocking the event
    loop. A store reads the file of an upload in a worker thread, so a slow disk
    does not stall the other transfers.

    The methods raise StoreError (ObjectNotFound for a read of a missing object)
    and never a transport error of the http library: the retries are the concern
    of the store, the core flow only decides what to do with a failed operation.
    """

    # what this store can promise, a class constant of the driver, see
    # Capabilities. The base class promises nothing
    CAPABILITIES = Capabilities()

    __slots__ = ()

    async def list(self, on_progress=None):
        """
        Every object and collection under the prefix of this store.

        One request for a store that lists a prefix in a page, more for one
        that walks a tree. The keys of the result are relative to the prefix.

        Args:
            on_progress (Callable[[ListProgress], None]): Called right before
                every listing request starts, with the collection it lists and
                its position among the requests known so far. None when the
                caller needs no progress. Defaults to None

        Returns:
            ObjectListing: The objects, the collections and the clock of the
                server

        Raises:
            StoreError: If the listing fails
        """
        raise NotImplementedError

    async def get(self, relative):
        """
        Read one object.

        Args:
            relative (str): Relative key of the object

        Returns:
            bytes: Content of the object

        Raises:
            ObjectNotFound: If the object does not exist
            StoreError: If the read fails
        """
        raise NotImplementedError

    async def verify(self, relative, md5, info, on_progress=None):
        """
        Prove that the stored bytes of one object are the content with this MD5.

        The core flow calls it when an answer about the object carries no MD5
        of its content: the listing of 123pan never does, and a COS object
        whose ETag is not an MD5 carries only the CRC64 of a HEAD. The store
        uses whatever the service answers to prove the stored object, which
        may cost one request (a 302 digest of 123pan, a HEAD of COS), never a
        download.

        Args:
            relative (str): Relative key of the object
            md5 (str): Lowercase hex MD5 of the local file
            info (ObjectInfo): What the mirror reported about the key, e.g. the
                entry of a listing or the answer of a PUT
            on_progress (Callable[[], None]): Called once right before the first
                verification request of this call is sent, after every local
                wait (the channel limiter); not called when the answer proves
                the object without a request or the call is refused before one.
                None when the caller needs no progress. Defaults to None

        Returns:
            bool: True when the stored object is proven to be this content,
                False when the store proves it is another content

        Raises:
            ObjectNotFound: If the object does not exist
            IncompleteStore: If the store cannot prove the content
            StoreError: If the proof fails
        """
        raise NotImplementedError

    async def verify_many(self, requests, on_progress=None):
        """
        Prove a batch of stored objects, yielding each result as it is ready.

        The default implementation proves only what a listing already states:
        an entry that carries the MD5 of the content yields that MD5 in input
        order. An entry without a digest cannot be proven by the base store,
        which has no server digest channel of its own, and raises
        IncompleteStore. A store with a digest channel or several proof
        channels overrides this method; the result contract stays the same.

        Args:
            requests (Iterable[VerifyRequest]): The objects to prove, built
                from the listing
            on_progress (Callable[[VerifyProgress], None]): Called once right
                before each proof request starts, with the key about to be
                proven; None when the caller needs no progress. Defaults to None

        Yields:
            VerifyResult: The stored MD5 of each request, at most once and in
                completion order

        Raises:
            StoreError: If a proof fails and aborts the batch
            IncompleteStore: If the store cannot prove an object

        Note:
            An async generator that owns background tasks must be consumed to
            the end, or closed with aclose() in the same task (e.g. in a
            try/finally), so the tasks are torn down cleanly
        """
        # imported lazily: the store package does not depend on the publish
        # flow at import time
        from alasio.deploy_dev.pack_server.publish.common import IncompleteStore

        for request in requests:
            info = request.info
            if info is not None and info.md5:
                if on_progress is not None:
                    on_progress(VerifyProgress(relative=request.relative))
                yield VerifyResult(relative=request.relative, md5=info.md5)
                continue
            raise IncompleteStore(
                f'"{request.relative}" is on the mirror with no MD5 of its content '
                f'that can be compared, so the store cannot prove which of the two '
                f'is the current one')

    async def put(
            self, relative, file, size, md5, content_type=None, cache_control=None,
            on_progress=None):
        """
        Write one object with a single request.

        The object is written once, never in parts: a multipart upload of an
        object storage does not produce the MD5 of the content as its ETag (it
        produces a digest of the part digests), and a listing that can no longer
        recognize the MD5 of a file would silently resend every large object of
        every run.

        Args:
            relative (str): Relative key of the object
            file (str): Path of the local file to send. The store opens it once
                per attempt, so a retried transfer starts at the beginning
            size (int): Size of the file in bytes, sent as Content-Length
            md5 (str): Lowercase hex MD5 of the content, sent as Content-MD5
            content_type (str): Content-Type of the object, the store default
                when None. Defaults to None
            cache_control (str): Cache-Control of the object, unset when None.
                Defaults to None
            on_progress (Callable[[], None]): Called once immediately before the
                first upload request of this call is sent, after every local wait
                (directory preparation, the upload limiter) and before the local
                file is opened; retries and re-upload cycles do not call it
                again. None when the caller needs no progress. Defaults to None

        Returns:
            ObjectInfo: What the server reports about the written object

        Raises:
            StoreError: If the write fails
        """
        raise NotImplementedError

    async def delete(self, relative, on_progress=None):
        """
        Delete one object, idempotently.

        A key that does not exist is a success: a cleanup run that deletes the
        same key twice, or deletes a key another run already removed, must not
        fail.

        Args:
            relative (str): Relative key of the object
            on_progress (Callable[[], None]): Called once immediately before the
                first delete request of this call is sent, after every local
                wait (the channel limiter); retries do not call it again. None
                when the caller needs no progress. Defaults to None

        Raises:
            StoreError: If the delete fails for another reason
        """
        raise NotImplementedError

    async def remove_dirs(self, relatives, on_progress=None):
        """
        Remove the given collections that are now empty.

        A store whose keys are flat has no collections and returns without doing
        anything. A store with collections removes only an empty one and never
        recurses: a collection that still holds an object is left as it is.

        Args:
            relatives (Iterable[str]): Relative keys of the collections that
                are candidates for removal, depth first (a folder before its
                parent)
            on_progress (Callable[[str], None]): Called once with the relative
                key of a candidate when the store starts handling it, after the
                wait for a removal slot and before the first request of that
                collection; a collection left in place does not call it again.
                None when the caller needs no progress. Defaults to None
        """
        raise NotImplementedError

    async def aclose(self):
        """
        Release the client of this store when the store created it.

        An injected client belongs to the caller and is not closed here. The
        method is idempotent, and a store must not send a request after it.
        """
        raise NotImplementedError


async def stat_local(path):
    """
    The os.stat of a local path, taken in a worker thread.

    Args:
        path (str): Path to look at

    Returns:
        os.stat_result: The stat of the path

    Raises:
        OSError: If the path cannot be stat'ed
    """
    import os

    return await trio.to_thread.run_sync(os.stat, path)


async def md5_local(path, chunk_size=1 << 20):
    """
    The size and the MD5 of a local file, computed in a worker thread.

    The digest is taken by a single worker call rather than one call per chunk:
    hashing costs CPU, and doing it on the event loop would stall the other
    transfers of the run for as long as the disk can read. The file is never
    held in memory.

    Args:
        path (str): Path of the file
        chunk_size (int): Bytes per read inside the worker. Defaults to 1 << 20

    Returns:
        tuple[int, str]: (size in bytes, lowercase hex MD5)

    Raises:
        OSError: If the file cannot be read
    """
    import hashlib

    def digest():
        hasher = hashlib.md5()
        size = 0
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(chunk_size), b''):
                hasher.update(chunk)
                size += len(chunk)
        return size, hasher.hexdigest()

    return await trio.to_thread.run_sync(digest)


def _first_failure(group):
    """
    The first leaf exception of a nursery group.

    Args:
        group (BaseExceptionGroup): The group a nursery raised

    Returns:
        BaseException: The first non-group exception of the group
    """
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            return _first_failure(error)
        return error
    return group
