"""
The scheduling primitives of the two-sided batch proof of 123pan.

`VerifyQueue` holds the unclaimed candidates of one verify_many() batch and
hands them out at both ends: the WebDAV digest channel takes the largest
pending object, the public direct link the smallest object it may read back.
`BatchState` holds the statistics and the breaker state the workers share
while they prove the batch.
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
