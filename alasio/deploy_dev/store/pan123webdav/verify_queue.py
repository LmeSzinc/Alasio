"""
The scheduling primitives of the two-sided batch proof of 123pan.

`VerifyQueue` holds the unclaimed candidates of one verify_many() batch and
hands them out at both ends: the WebDAV digest channel takes the largest
pending object, the public direct link the smallest object it may read back.
`BatchState` holds the statistics and the breaker state the workers share
while they prove the batch. `WorkerReady` is the start barrier of the two
worker pools: every worker claims its first request before any worker touches
the network.
"""

from collections import deque

import msgspec


class BatchState(msgspec.Struct):
    """
    The statistics and breaker state shared by the workers of one batch.

    Attributes:
        circuit_open (bool): True once consecutive direct-link failures opened
            the breaker for the rest of the batch
        consecutive_failures (int): Direct-link failures since the last success
        fallback_count (int): Objects the direct link gave up and WebDAV proved
        last_failure (str): Reason of the latest direct-link failure
        readback_files (int): Objects proven through the direct link
        readback_bytes (int): Bytes read back through the direct link
        digest_files (int): Objects proven through the WebDAV digest
    """

    circuit_open: bool = False
    consecutive_failures: int = 0
    fallback_count: int = 0
    last_failure: str = ''
    readback_files: int = 0
    readback_bytes: int = 0
    digest_files: int = 0


class VerifyQueue:
    """
    The unclaimed candidates of one verify_many() batch, smallest first.

    The candidates are split once, at construction: `high` holds every request
    ordered by the size the listing reported, smallest first, and `low` holds
    the requests the direct link may read back, also smallest first. WebDAV
    takes the largest unclaimed request from the end of `high` through
    get_webdav(); the direct link takes the smallest unclaimed request from the
    front of `low` through get_cdn(). A request claimed at one end is skipped
    at the other, and a request is handed out once.

    Attributes:
        high (list): The unclaimed requests of both channels, sorted by the
            size the listing reported (ties keep the order of the batch)
        low (deque): The unclaimed requests the direct link may read back, in
            the same order
        max_bytes (int): Largest object the direct link may read back; 0 means
            no request is eligible
    """

    def __init__(self, requests, max_bytes=0):
        """
        Args:
            requests (Iterable[VerifyRequest]): The candidates of the batch
            max_bytes (int): Largest object the direct link may read back; 0
                disables the direct link for the whole batch
        """
        self.max_bytes = max_bytes
        self.high = sorted(requests, key=lambda request: request.info.size)
        self.low = deque(
            request for request in self.high if self.eligible(request))
        # keys already handed out by either end
        self._claimed = set()

    def eligible(self, request):
        """
        Whether the direct link may read back one request.

        Args:
            request (VerifyRequest): The request to check

        Returns:
            bool: True when the object fits the readback bound and its key can
                be addressed by the direct link
        """
        if self.max_bytes <= 0:
            return False
        if request.info.size > self.max_bytes:
            return False
        if '%' in request.relative or '#' in request.relative:
            return False
        return True

    def get_webdav(self):
        """
        Take the largest unclaimed request for the WebDAV channel.

        Returns:
            VerifyRequest: The request, None when none is unclaimed
        """
        while self.high:
            request = self.high.pop()
            if request.relative in self._claimed:
                continue
            self._claimed.add(request.relative)
            return request
        return None

    def get_cdn(self):
        """
        Take the smallest unclaimed request the direct link may read back.

        Returns:
            VerifyRequest: The request, None when no eligible request is
                unclaimed
        """
        while self.low:
            request = self.low.popleft()
            if request.relative in self._claimed:
                continue
            self._claimed.add(request.relative)
            return request
        return None


class WorkerReady:
    """
    The start barrier of the two worker pools of one verify_many() batch.

    No worker touches the network before both pools claimed their first
    requests: the direct-link workers claim the smallest eligible keys and the
    WebDAV workers claim the largest keys. Each worker calls mark_cdn_ready()
    or mark_webdav_ready() once it claimed its first request, the scheduler
    waits for the direct-link pool before starting the WebDAV pool, and the
    workers wait in wait_all_ready() until both pools are ready.
    """

    def __init__(self, cdn_workers, webdav_workers):
        """
        Args:
            cdn_workers (int): Number of direct-link workers; 0 means the pool
                is absent and its side is ready from the start
            webdav_workers (int): Number of WebDAV workers; 0 means the pool
                is absent and its side is ready from the start

        Raises:
            ValueError: If a worker count is not a non-negative integer
        """
        # local import: the base package is importable without the async stack
        import trio

        self._cdn_pending = self._validate_count('cdn_workers', cdn_workers)
        self._webdav_pending = self._validate_count('webdav_workers', webdav_workers)
        self._cdn_ready = trio.Event()
        self._webdav_ready = trio.Event()
        if self._cdn_pending == 0:
            self._cdn_ready.set()
        if self._webdav_pending == 0:
            self._webdav_ready.set()

    @staticmethod
    def _validate_count(name, value):
        """
        Check one worker count.

        Args:
            name (str): Argument name for the error message
            value: Count of workers

        Returns:
            int: The validated count

        Raises:
            ValueError: If the count is not a non-negative integer
        """
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f'{name} must be a non-negative integer: {value!r}')
        return value

    def mark_cdn_ready(self):
        """
        Mark one direct-link worker as having claimed its first request.

        Raises:
            RuntimeError: If called more times than the pool has workers
        """
        if self._cdn_pending <= 0:
            raise RuntimeError('mark_cdn_ready called more times than cdn_workers')
        self._cdn_pending -= 1
        if self._cdn_pending == 0:
            self._cdn_ready.set()

    async def wait_cdn_ready(self):
        """Wait until every direct-link worker claimed its first request."""
        await self._cdn_ready.wait()

    def mark_webdav_ready(self):
        """
        Mark one WebDAV worker as having claimed its first request.

        Raises:
            RuntimeError: If called more times than the pool has workers
        """
        if self._webdav_pending <= 0:
            raise RuntimeError('mark_webdav_ready called more times than webdav_workers')
        self._webdav_pending -= 1
        if self._webdav_pending == 0:
            self._webdav_ready.set()

    async def wait_webdav_ready(self):
        """Wait until every WebDAV worker claimed its first request."""
        await self._webdav_ready.wait()

    async def wait_all_ready(self):
        """Wait until both worker pools claimed their first requests."""
        await self._cdn_ready.wait()
        await self._webdav_ready.wait()
