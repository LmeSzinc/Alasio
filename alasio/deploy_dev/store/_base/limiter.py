"""
The per-operation concurrency limiters of a store.

A service may throttle by request rate, not by concurrency, and the rate may
differ by operation. Raising concurrency does not raise the sustained rate, it
only lengthens latency, so the caller side holds one trio.CapacityLimiter per
operation: a slow operation keeps only its own places and never blocks
another.
"""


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
        # local import: the base package is importable without the async stack
        import trio

        if not isinstance(limits, dict):
            raise ValueError(
                f'concurrency must be a mapping of operation to a limit: {limits!r}')
        validated = {}
        for name, limit in limits.items():
            try:
                value = int(limit)
            except (TypeError, ValueError):
                raise ValueError(
                    f'concurrency of "{name}" is not an integer: "{limit}"') from None
            if value < 1:
                raise ValueError(
                    f'concurrency of "{name}" must be at least 1: {value}')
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
            raise KeyError(f'unknown operation: "{name}"') from None
