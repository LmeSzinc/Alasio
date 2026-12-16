"""
The concurrency limiters of a store.

A service may throttle by request rate, not by concurrency, and the rate may
differ by operation. Raising concurrency does not raise the sustained rate, it
only lengthens latency, so the caller side holds one trio.CapacityLimiter per
operation: a slow operation keeps only its own places and never blocks
another.

Besides the per-operation limiters a store has one channel-wide limiter: the
global lock of every request the channel sends, whatever operation it is. An
API whose operations share one budget uses the channel limiter alone, while
an API with a different limit per operation bounds each request by both:
entering `limiter.get(operation)` takes a place of the operation and a place
of the channel lock, in that order.

Every channel defines the default concurrency as a dictionary with a required
'default' entry holding the channel-wide limit and optional operation entries.
"""


class _OperationLimit:
    """
    The context manager of one operation and the channel-wide lock.

    Each call of Limiter.get() builds a fresh instance, so the state of the
    acquisition belongs to one `async with` block and two tasks never share it.
    """

    __slots__ = ('_limiter', '_operation', '_default')

    def __init__(self, limiter, operation):
        """
        Args:
            limiter (Limiter): The limiter that owns the channel lock
            operation (trio.CapacityLimiter): The limiter of the operation
        """
        self._limiter = limiter
        self._operation = operation
        self._default = None

    async def __aenter__(self):
        """
        Take the operation place first, then the channel place.

        Taking the operation first keeps a task waiting on a saturated
        operation from holding a channel place another operation could use.

        Returns:
            _OperationLimit: This context manager
        """
        await self._operation.acquire()
        try:
            default = self._limiter.get_default()
            await default.__aenter__()
        except BaseException:
            self._operation.release()
            raise
        self._default = default
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        """
        Release the channel place, then the operation place.
        """
        default = self._default
        self._default = None
        try:
            if default is not None:
                await default.__aexit__(exc_type, exc_value, traceback)
        finally:
            self._operation.release()
        return False

    def __getattr__(self, name):
        # the counters and statistics of the operation limiter stay readable
        # from `limiter.get(name)`, e.g. total_tokens and borrowed_tokens
        return getattr(self._operation, name)


class Limiter:
    """
    One trio.CapacityLimiter per operation plus the channel-wide limiter.

    Attributes:
        limits (dict): Operation name -> maximum number of requests in flight;
            the 'default' entry is the channel-wide limit
        default_limit (int): Maximum number of requests in flight across every
            operation of the channel, the 'default' entry of limits
    """

    def __init__(self, limits, overrides=None):
        """
        Args:
            limits (dict): The default concurrency dictionary of the channel:
                operation name -> maximum number of requests in flight at once,
                at least 1, with the required 'default' entry holding the
                channel-wide limit. A channel with one budget for every
                request maps only 'default'
            overrides (dict | int): Overrides of the limits of the channel. A
                mapping may update any operation of limits and the 'default'
                entry; an integer sets the channel-wide limit alone. Unknown
                operation names are refused. Defaults to None

        Raises:
            ValueError: If limits is not a mapping, the 'default' entry is
                missing, or any limit is not a positive integer
        """
        # local import: the base package is importable without the async stack
        import trio

        if not isinstance(limits, dict):
            raise ValueError(
                f'concurrency must be a mapping of operation to a limit: {limits!r}')
        validated = {}
        for name, limit in limits.items():
            validated[name] = self._validate(name, limit)
        if 'default' not in validated:
            raise ValueError('concurrency must define the "default" channel limit')
        if overrides is not None:
            if isinstance(overrides, bool):
                raise ValueError(
                    f'concurrency must be a mapping of operation to a limit or an '
                    f'integer: {overrides!r}')
            if isinstance(overrides, int):
                validated['default'] = self._validate('default', overrides)
            elif isinstance(overrides, dict):
                unknown = sorted(set(overrides) - set(validated))
                if unknown:
                    raise ValueError(f'concurrency has unknown operations: {unknown}')
                for name, limit in overrides.items():
                    validated[name] = self._validate(name, limit)
            else:
                raise ValueError(
                    f'concurrency must be a mapping of operation to a limit or an '
                    f'integer: {overrides!r}')
        self.limits = validated
        self.default_limit = validated['default']
        self._default = trio.CapacityLimiter(self.default_limit)
        self._limiters = {
            name: trio.CapacityLimiter(limit)
            for name, limit in validated.items()
            if name != 'default'
        }

    @staticmethod
    def _validate(name, limit):
        """
        Normalize one limit to a positive integer.

        Args:
            name (str): Operation name of the limit, 'default' for the channel
                limit
            limit: Value of the limit

        Returns:
            int: The limit as a positive integer

        Raises:
            ValueError: If the value is not a positive integer
        """
        if isinstance(limit, bool):
            raise ValueError(
                f'concurrency of "{name}" is not an integer: "{limit}"')
        try:
            value = int(limit)
        except (TypeError, ValueError):
            raise ValueError(
                f'concurrency of "{name}" is not an integer: "{limit}"') from None
        if value < 1:
            raise ValueError(
                f'concurrency of "{name}" must be at least 1: {value}')
        return value

    def get_default(self):
        """
        The global lock of the channel, usable as
        `async with limiter.get_default():`.

        Returns:
            trio.CapacityLimiter: The limiter shared by every operation of the
                channel
        """
        return self._default

    def get(self, name):
        """
        The limiter of one operation, usable as `async with limiter.get(name):`.

        The returned context manager holds both the place of the operation and
        the global lock of the channel, so `async with limiter.get(name):` is
        the one limit every request of an operation has to pass.
        `get('default')` returns the channel limiter itself, which is the same
        as `get_default()`.

        Args:
            name (str): Name of the operation

        Returns:
            _OperationLimit | trio.CapacityLimiter: The limit of the operation;
                the channel limiter for 'default'

        Raises:
            KeyError: If the operation has no limiter
        """
        if name == 'default':
            return self._default
        try:
            operation = self._limiters[name]
        except KeyError:
            raise KeyError(f'unknown operation: "{name}"') from None
        return _OperationLimit(self, operation)

    def get_concurrency(self, name):
        """
        The effective concurrency of one operation.

        A request of the operation takes a place of both the operation limiter
        and the channel-wide limiter, so no more than the returned number of
        its requests can be in flight at once.

        Args:
            name (str): Name of the operation, 'default' for the channel limit

        Returns:
            int: Maximum number of requests of the operation in flight at once

        Raises:
            KeyError: If the operation has no limiter
        """
        if name == 'default':
            return self.default_limit
        try:
            limit = self.limits[name]
        except KeyError:
            raise KeyError(f'unknown operation: "{name}"') from None
        return min(limit, self.default_limit)
