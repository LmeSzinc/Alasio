"""
The result of one repair pass, and the shapes it is counted and sent in.

These structs are the only thing that leaves the repair: a worker logs the events
of the pass it ran, and the repair subprocess encodes the report of each config
for the backend to replay. Nothing here talks to the database, so a process that
only re-logs a report pays for no more than this module.

`ConfigRepairEvent` is both the plan of a row and the outcome of it: the scan
fills in what to write and what that write changes, the lock settles the same
instance, and the caller reads the result off it. A row that turns out to need
nothing produces no event at all.

A struct also knows how to describe itself: the line a user reads for a row lives
on the row, so the worker that repaired it and the backend that replays its report
write the same text without sharing a formatter.
"""
from typing import Any, Tuple, Union

from msgspec import Struct
from msgspec.structs import replace
from msgspecerror import ErrorInfo

from alasio.logger import logger


class ConfigRepairEvent(Struct, omit_defaults=True):
    """
    One row a repair pass touched: what applying it changes, and what stopped it.

    Attributes:
        task (str):
        group (str):
        set_events (Tuple[Any, ...]): The edits a page replays to end where the
            row does: one per entry the write adds or changes. Empty when no
            value a reader sees moves.
        model (Any): Validation model of the group, kept to re-plan the row from
            the bytes read under the lock. Never part of a report.
        old (bytes): Bytes the plan was made from. Cleared before a report.
        new (bytes): Bytes to write, None for a row that is not written. Staying
            on the event is how a report tells a written row from a failed one.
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

    def format_line(self, config_name):
        """
        The one line that describes this row, naming every reason it carries.

        Nothing is summarised: a row can fail for a handful of reasons and all of
        them are what a user needs to decide whether the model or the stored value
        is wrong. The messages of msgspecerror already name the value and its
        path, so a repaired row is described by the library that repaired it.

        Args:
            config_name (str): The config database the row belongs to.

        Returns:
            str: e.g. ``Config data repaired at "example" Main.Scheduler:
                Expected `bool`, got `str` - at `$.Enable` ``
        """
        where = f'"{config_name}" {self.task}.{self.group}'
        if self.removed:
            return f'Config data removed at {where}'
        if self.new is None:
            return f'Config data repair failed at {where}: {self.error_text()}'
        if not self.errors:
            # Nothing was wrong with the value, only with the bytes it was stored
            # as: no arg was rejected, so there is no error to quote
            return f'Config data compacted at {where}'
        return f'Config data repaired at {where}: {self.error_text()}'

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
        repair or a compaction that succeeded is information, and so is a removed
        leftover: the mod stopped declaring that group, which is a normal update,
        not a fault of anything stored.

        Args:
            config_name (str): The config database the row belongs to.
        """
        message = self.format_line(config_name)
        if self.removed or (self.new is not None and not self.errors):
            logger.info(message)
            return
        logger.warning(message)


class ConfigRepairReport(Struct):
    """
    One repair pass, as the caller on the other side of a process needs it.

    A pass accumulates the same numbers while it runs; this is the snapshot it
    encodes once the pass is over. The events are the whole story of what
    happened, so the report does not repeat them: no list of written bytes and no
    flattened copy of the set events, both of which a reader can take from the
    event of the row that carries them.

    Attributes:
        scanned (int): Rows the pass saw.
        checked (int): Rows the pass validated against a model.
        repaired (int): Rows written back to replace a value the model rejected.
        compacted (int): Rows written back only to drop bytes this model would
            not write.
        skipped (int): Rows the lock found nothing to do for.
        replanned (int): Rows whose plan was rebuilt from the in-lock read.
        failed (int): Rows that could not be repaired.
        removed (int): Leftover rows deleted.
        events (Tuple[ConfigRepairEvent, ...]): One per row that was written,
            removed or failed, in the order the pass saw them.
    """
    scanned: int = 0
    checked: int = 0
    repaired: int = 0
    compacted: int = 0
    skipped: int = 0
    replanned: int = 0
    failed: int = 0
    removed: int = 0
    events: Tuple[ConfigRepairEvent, ...] = ()

    @classmethod
    def from_pass(cls, repair):
        """
        The snapshot of a finished pass.

        Args:
            repair (ConfigRepair): A pass that has settled.

        Returns:
            ConfigRepairReport: Counts and events. What a row was planned from is
                cleared: a model can not be encoded at all, and the bytes of the
                scan mean nothing to the process that only logs the outcome. The
                bytes to write stay, they are how a written row is told from a
                failed one once this report is all the reader has.
        """
        return cls(
            scanned=repair.scanned,
            checked=repair.checked,
            repaired=repair.repaired,
            compacted=repair.compacted,
            skipped=repair.skipped,
            replanned=repair.replanned,
            failed=repair.failed,
            removed=repair.removed,
            events=tuple(replace(event, model=None, old=None) for event in repair.events))

    def log(self, config_name):
        """
        Write one line per event of this pass, in the order the pass saw them.

        A process that ran the pass and a process that replayed its report write
        the same text, because the text is a method of the event.

        Args:
            config_name (str): The config database the pass ran over.
        """
        for event in self.events:
            event.log(config_name)
