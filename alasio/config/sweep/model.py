"""
The result of one sweep job, and the shapes it is counted and sent in.

These structs are the only thing that leaves the sweep: a worker logs the events
of the pass it ran, and the sweep subprocess encodes the result of each config
for the backend to replay. Nothing here talks to the database, so a process that
only re-logs a result pays for no more than this module.

`ConfigSweepEvent` is both the plan of a row and the outcome of it: the scan
fills in what to write and what that write changes, the lock settles the same
instance, and the caller reads the result off it. A row that turns out to need
nothing produces no event at all.

A struct also knows how to describe itself: the line a user reads for a row lives
on the row, the line of a whole config lives on the result of that job, so the
worker that swept it and the backend that replays its result write the same
text without sharing a formatter.
"""
from typing import Any, Tuple, Union

from msgspec import DecodeError, Struct, ValidationError
from msgspec.msgpack import decode as msgpack_decode
from msgspec.structs import replace
from msgspecerror import ErrorInfo, ErrorType

from alasio.ext.cache import cached_property
from alasio.logger import logger
from alasio.logger.utils import LOG_LEVELS

# Events one config may carry in a result. A config of a few hundred rows where
# every row is broken would otherwise fill the log of the backend with one
# config's worth of lines; the overflow is counted and reported as one line.
MAX_EVENTS = 200


def has_rejected_value(errors):
    """
    Whether these errors mean the model refused a value, rather than only bytes
    it would not write.

    An arg the model does not declare is dropped by the conversion without
    changing a value a reader sees: every reader answered that arg from the
    model default before the conversion and does so after it. Such an error is
    therefore a compaction, and the row holding it is one a writer of this model
    would have written differently, not one that holds a wrong value.

    Args:
        errors (tuple[ErrorInfo, ...]): Errors of one row, as msgspecerror
            reported them, plus the reasons this package states itself.

    Returns:
        bool: True when at least one error is not UNKNOWN_FIELD
    """
    return any(error.type is not ErrorType.UNKNOWN_FIELD for error in errors)


class ConfigSweepEvent(Struct, omit_defaults=True, dict=True):
    """
    One row a sweep pass touched: what applying it changes, and what stopped it.

    ``dict=True`` is what gives an instance a ``__dict__``, and that is where the
    answer of `is_validation` is cached: the line, its level and the counter each ask
    for it. It adds no field and changes no byte, because a struct is written as
    the map of its fields either way.

    Attributes:
        task (str):
        group (str):
        set_events (Tuple[Any, ...]): The edits a page replays to end where the
            row does: one per entry the write adds or changes. Empty when no
            value a reader sees moves.
        model (Any): Validation model of the group, kept to re-plan the row from
            the bytes read under the lock. Never part of a result.
        old (bytes): Bytes the plan was made from. Cleared before a result.
        new (bytes): Bytes to write, None for a row that is not written. Staying
            on the event is how a result tells a written row from a failed one.
        errors (Tuple[ErrorInfo, ...]): Why. Exactly what msgspecerror reported,
            plus a reason this module states itself when the library had nothing
            to say: a model that cannot be built, a row that cannot be encoded, a
            transaction that rolled back.
        removed (bool): True for a leftover row being deleted.
    """
    task: str
    group: str
    # Carried as plain maps once encoded: a ConfigSetEvent can not be decoded
    # (its `error` is a union holding an Exception), so this field is typed Any,
    # the same way the events of a report have always travelled.
    set_events: Tuple[Any, ...] = ()
    model: Any = None
    old: Union[bytes, None] = None
    new: Union[bytes, None] = None
    errors: Tuple[ErrorInfo, ...] = ()
    removed: bool = False

    @cached_property
    def is_validation(self):
        """
        Whether the row held a value the model refused, rather than only bytes
        it would not write.

        An arg the model does not declare is dropped by the conversion without
        changing a value a reader sees, so a row holding one is rewritten and
        reported as a compaction, the same as an entry restating a default.

        Not a field: the wire format stays the field map it always was, so a
        result replayed by another process answers this the same way without the
        payload carrying a second copy of the answer. Cached on the instance,
        which is safe because `errors` is set when the event is built and never
        rewritten in place: a later change goes through `replace()`, which builds
        a new instance with an empty cache, and a decoded event is a new instance
        too.

        Returns:
            bool: True when at least one error is not UNKNOWN_FIELD
        """
        return has_rejected_value(self.errors)

    def format_line(self, config_name):
        """
        The one line that describes this row, naming every reason it carries.

        Nothing is summarised: a row can fail for a handful of reasons and all of
        them are what a user needs to decide whether the model or the stored value
        is wrong. The messages of msgspecerror already name the value and its
        path, so a validated row is described by the library that produced the
        value.

        A compaction names no reason when nothing was reported at all: the row held
        no value the model refused and no entry it dropped, so the only thing that
        changed is bytes nobody reads differently. A row that lost an arg the model
        does not declare does carry that arg, and the line names it: the arg is what
        the write is about.

        Args:
            config_name (str): The config database the row belongs to.

        Returns:
            str: e.g. ``Config data validated at "example" Main.Scheduler:
                Expected `bool`, got `str` - at `$.Enable` ``
        """
        where = f'"{config_name}" {self.task}.{self.group}'
        if self.removed:
            return f'Config data removed at {where}'
        if self.new is None:
            return f'Config data validation failed at {where}: {self.error_text()}'
        if not self.errors:
            # Nothing was wrong with the value, only with the bytes it was stored
            # as: no arg was rejected and none was dropped, so there is no error
            # to quote
            return f'Config data compacted at {where}'
        if not self.is_validation:
            # Only args the model does not declare: no value a reader sees moves,
            # and the arg that was dropped is what the write is about
            return f'Config data compacted at {where}: {self.error_text()}'
        return f'Config data validated at {where}: {self.error_text()}'

    def error_text(self):
        """
        The messages of the errors of this row, joined for one line.

        Returns:
            str: ``Expected `bool`, got `str` - at `$.Enable`; ...``, or
                ``no error reported`` for an event that carries none.
        """
        if not self.errors:
            return 'no error reported'
        return '; '.join(error.msg for error in self.errors)

    def log(self, config_name):
        """
        Write the line of this row to the log of this process.

        Only a row that failed is a warning: a user may have to act on one. A
        validated row or a compaction that succeeded is information, and so is a
        removed leftover: the mod stopped declaring that group, which is a normal
        update, not a fault of anything stored. A row that only lost an arg the
        model does not declare is a compaction too, whatever error the conversion
        reported for it.

        Args:
            config_name (str): The config database the row belongs to.
        """
        message = self.format_line(config_name)
        if self.removed or (self.new is not None and not self.is_validation):
            logger.info(message)
            return
        logger.warning(message)


class ConfigSweepResult(Struct, omit_defaults=True):
    """
    What one sweep job answered: the pass it ran, and where it ran.

    A config is swept by another process, so its whole outcome goes back to
    the caller in this one struct: which config it was, which mod owned it, how
    long it took, the counts of the pass, and the events that explain them. A job
    that could not run a pass at all carries the reason instead.

    Attributes:
        config (str): Config database the job ran over.
        mod (str): Mod the child resolved for it, '' when it could not.
        seconds (float): Wall clock of the pass, 0 when it did not run.
        error (str): Why the job never ran a pass, '' for a job that ran. A row
            that failed is counted in `failed` and explained by its event; this
            field is about the config as a whole.
        scanned (int): Rows the pass saw.
        checked (int): Rows the pass checked: a model was resolved for the row,
            or it holds the empty map a group reset writes, which already means
            every arg at its default.
        validated (int): Rows written back to replace a value the model rejected.
        compacted (int): Rows written back only to drop bytes this model would
            not write.
        skipped (int): Rows the lock found nothing to do for.
        replanned (int): Rows whose plan was rebuilt from the in-lock read.
        failed (int): Rows that could not be validated.
        removed (int): Leftover rows deleted.
        dropped (int): Events left out of `events` because of MAX_EVENTS.
        events (Tuple[ConfigSweepEvent, ...]): One per row that was written,
            removed or failed, in the order the pass saw them.
        log_messages (Tuple[Tuple[str, str], ...]): Lines the job logged while it
            ran, as (level, message) pairs. The child of a sweep runs with a
            muted logger, so these lines travel with the result and the backend
            writes them again at the level they were logged with.
    """
    config: str
    mod: str = ''
    seconds: float = 0.0
    error: str = ''
    scanned: int = 0
    checked: int = 0
    validated: int = 0
    compacted: int = 0
    skipped: int = 0
    replanned: int = 0
    failed: int = 0
    removed: int = 0
    dropped: int = 0
    events: Tuple[ConfigSweepEvent, ...] = ()
    log_messages: Tuple[Tuple[str, str], ...] = ()

    @classmethod
    def from_pass(cls, config_name, sweep, mod='', seconds=0.0):
        """
        The result of one job, from the pass it ran.

        Args:
            config_name (str): Config database the job ran over.
            sweep (ConfigSweep): A pass that has settled.
            mod (str): Mod the child resolved for it.
            seconds (float): Wall clock of the pass.

        Returns:
            ConfigSweepResult: The counts and events of the pass. What a row was
                planned from is cleared: a model can not be encoded at all, and
                the bytes of the scan mean nothing to the process that only logs
                the outcome. The bytes to write stay, they are how a written row
                is told from a failed one once this result is all the reader has.
                Events beyond MAX_EVENTS are counted in `dropped` instead of
                listed: a config where every row is broken must not fill the log
                of the backend by itself.
        """
        events = tuple(replace(event, model=None, old=None) for event in sweep.events)
        dropped = 0
        if len(events) > MAX_EVENTS:
            dropped = len(events) - MAX_EVENTS
            events = events[:MAX_EVENTS]
        return cls(
            config=config_name,
            mod=mod,
            seconds=seconds,
            scanned=sweep.scanned,
            checked=sweep.checked,
            validated=sweep.validated,
            compacted=sweep.compacted,
            skipped=sweep.skipped,
            replanned=sweep.replanned,
            failed=sweep.failed,
            removed=sweep.removed,
            dropped=dropped,
            events=events,
        )

    @classmethod
    def failed_job(cls, config_name, error, mod=''):
        """
        The result of a job that could not run at all.

        Named after the job and not after `failed`: that attribute is the count
        of rows the pass could not validate, and a struct field wins over a
        method of the same name.

        Args:
            config_name (str): Config database the job was for.
            error (str): Why it could not run.
            mod (str): Mod the child resolved before it stopped, '' when unknown.

        Returns:
            ConfigSweepResult: A result with no pass behind it.
        """
        return cls(config=config_name, mod=mod, error=error)

    @classmethod
    def decode(cls, data):
        """
        Read the result one child sent through the pipe.

        Args:
            data (bytes): The msgpack payload of the child.

        Returns:
            ConfigSweepResult | None: None when the bytes are not a result,
                which is a warning and never an error: the run still wrote what it
                wrote.
        """
        try:
            return msgpack_decode(data, type=cls)
        except (DecodeError, ValidationError) as e:
            logger.warning(f'[ConfigSweep] Unreadable result: {e}')
            return None

    def log(self):
        """
        Write what this job did: what it logged, its events, then its line.

        The lines the job itself logged come first: the sweep subprocess runs
        with a muted logger, so a cleanup that was skipped or a key declared
        with two models would otherwise never reach the backend log. Each line
        is written again at the level it was logged with, before the events
        that explain the counts.
        """
        # The level a captured line can carry, and the logger method that writes
        # it again at that level. A level a result does not name is replayed as
        # a warning: a line the backend is given is a line worth reading.
        level_methods = {level: level.lower() for level in LOG_LEVELS}
        for level, message in self.log_messages:
            getattr(logger, level_methods.get(level, 'warning'))(message)
        for event in self.events:
            event.log(self.config)
        if self.error:
            logger.warning(f'[ConfigSweep] "{self.config}" failed: {self.error}')
            return
        logger.info(
            f'[ConfigSweep] "{self.config}" (mod="{self.mod}"): '
            f'rows={self.scanned} checked={self.checked} validated={self.validated} '
            f'compacted={self.compacted} removed={self.removed} skipped={self.skipped} '
            f'failed={self.failed} {self.seconds:.2f}s')
        if self.dropped:
            logger.warning(
                f'[ConfigSweep] "{self.config}": {self.dropped} more events were not listed')

    @classmethod
    def log_finished(cls, results, seconds, expected=0):
        """
        Write the line of a whole run, and say what never reported.

        Args:
            results (list[ConfigSweepResult]): Results the caller received, in
                the order the child sent them.
            seconds (float): Wall clock of the run in the caller.
            expected (int): Jobs of the run, to tell a missing result from a run
                that ended early.
        """
        if expected > len(results):
            logger.warning(f'[ConfigSweep] Process ended without a result for '
                           f'{expected - len(results)} of {expected} configs')
        rows = validated = compacted = removed = skipped = failed = 0
        for result in results:
            if result.error:
                # The job never ran a pass: the config is exactly as broken as
                # it was, whatever counts a pass of it would have said
                failed += 1
                continue
            rows += result.scanned
            validated += result.validated
            compacted += result.compacted
            removed += result.removed
            skipped += result.skipped
            failed += result.failed
        logger.info(
            f'[ConfigSweep] Finished: configs={len(results)} rows={rows} validated={validated} '
            f'compacted={compacted} removed={removed} skipped={skipped} failed={failed} {seconds:.2f}s')
