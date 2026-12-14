"""
The per-operation concurrency limiters of the 123pan WebDAV API.

123pan throttles by request rate, not by concurrency, and the rate differs
by operation: the write path (PUT) sustains about 2 req/s, the GET producing
the 302 digest, GET 404 and DELETE about 5 req/s, while PROPFIND is not held
to those rates. Raising concurrency does not raise the sustained rate, it
only lengthens latency, so the caller side holds one trio.CapacityLimiter per
operation: a slow operation keeps only its own places and never blocks
another.
"""

import trio


class Limiter:
    """
    One trio.CapacityLimiter per operation, built from a mapping of limits.

    Attributes:
        limits (dict): Operation name -> maximum number of requests in flight
    """

    def __init__(self, limits):
        """
        Args:
            limits (dict): Operation name -> maximum number of requests in
                flight at once, at least 1

        Raises:
            ValueError: If limits is not a mapping or a limit is not a
                positive integer
        """
        if not isinstance(limits, dict):
            raise ValueError(
                f'WebDAV concurrency must be a mapping of operation to a limit: {limits!r}')
        validated = {}
        for name, limit in limits.items():
            try:
                value = int(limit)
            except (TypeError, ValueError):
                raise ValueError(
                    f'WebDAV concurrency of "{name}" is not an integer: "{limit}"') from None
            if value < 1:
                raise ValueError(
                    f'WebDAV concurrency of "{name}" must be at least 1: {value}')
            validated[name] = value
        self.limits = validated
        self._limiters = {
            name: trio.CapacityLimiter(limit)
            for name, limit in validated.items()
        }

    def get(self, name):
        """
        The limiter of one operation, usable as `async with limiter.get(name):`.

        Args:
            name (str): Name of the operation

        Returns:
            trio.CapacityLimiter: The limiter of the operation

        Raises:
            KeyError: If the operation has no limiter
        """
        try:
            return self._limiters[name]
        except KeyError:
            raise KeyError(f'unknown WebDAV operation: "{name}"') from None
