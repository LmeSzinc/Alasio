"""
Validate stored config rows, compact the rows a writer would store differently,
delete unused rows, and keep the bytes of a row in the form the writers produce.

A sweep has two actions per row: validate and compact. Validation writes back the
model instance `msgspecerror.load_msgpack_with_default()` built, so a value a
reader would reject becomes a value a reader accepts; compaction rewrites a row
whose bytes no writer of this model would produce. The repair algorithm is not
implemented here: `load_msgpack_with_default()` walks the error path, deletes or
replaces the failing entry and re-validates until the model accepts the row, which
is far more than a patcher of this module could do. A plan stores what that call
returned and nothing else: deciding what a broken row is worth is the business of
the library, and a second algorithm here would be a second implementation to keep
in sync with it.

A row a reader accepts is not necessarily written the way a writer would write
it. Every writer stores `msgpack_encode(model instance)`, which omits the args
holding their default, and the reader drops an entry the model no longer
declares; so a row keeps a deleted arg, or an entry restating a default, with no
value wrong in it. The same plan answers that too, without a second opinion
about values: encode the object the library returned and compare it with the
stored bytes. What differs is bytes nobody would write today, and writing them
back changes no value a reader sees.

A pass is one object, `ConfigSweep`. It scans outside any transaction, then
settles the whole config in a single ``BEGIN IMMEDIATE``: every planned row is
re-read under the lock, a value that changed since the scan is validated again
from the bytes that are actually stored, and the leftovers are deleted in the
same transaction. No reader sees half of a pass, a failure leaves the config
exactly as it was, and there is no window where the lock is dropped between a
read and the write that depends on it.

The plan of a row and the outcome of it are one object, `ConfigSweepEvent`:
the scan fills in what to write and what that write changes, the lock settles it
in place, and the caller reads the outcome off the same instance. A row therefore
never has two records that can disagree. A row that turns out to need nothing
produces no event at all: it is a count, not a fact worth reporting.

The class takes the mod instead of being a method of it: a sweep is not part of
the runtime API of a mod, and a process that only spawns the sweep never
imports this module.
"""
from msgspec import NODEFAULT, DecodeError, EncodeError, ValidationError
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspec.structs import replace
from msgspecerror import ErrorCtx, ErrorInfo, ErrorType, load_msgpack_with_default

from alasio.config.entry.model import ConfigSetEvent
from alasio.config.sweep.model import ConfigSweepEvent, has_rejected_value
from alasio.config.table.config import AlasioConfigTable, ConfigRow

# What msgspec raises for a payload it cannot read: not msgpack at all, cut off
# half way, or bytes that are not valid UTF-8 where the model wants a str
DECODE_ERRORS = (ValidationError, DecodeError, UnicodeDecodeError)
# What it raises for a value it cannot write: a str it cannot encode as UTF-8,
# or a field holding a type the msgpack encoder has no rule for
ENCODE_ERRORS = (EncodeError, UnicodeEncodeError, TypeError)


class ConfigSweepError(Exception):
    """
    Raised when a write cannot be trusted to have written what it read.

    Only a broken transaction or a wrong column type gets here: inside the lock
    the bytes read are the bytes written, so a failed comparison is a bug, not
    a lost race.
    """
    pass


def plan_group_validate(task, group, model, old, compact=True):
    """
    Plan the write that makes a stored row match its model.

    The write comes from `msgspecerror.load_msgpack_with_default()`: with
    ``guess_default=False`` it drops only the failing entry, the minimal change
    that makes the row valid, and returns the model instance the row is worth.
    That instance is what gets stored, so a row that a reader would fall back on
    becomes a row a reader accepts, and nothing in this module decides what the
    validated value is.

    A row the library accepts needs no validation write, but its bytes can still
    be ones no writer would produce: an entry the model no longer declares, or an
    entry restating the default of its arg. `compact` plans those too, using
    nothing but the object the library returned: what the writers store is
    `encode(model instance)`, so a row whose bytes differ from that is a row
    written by an older model. Writing it back changes no value a reader sees:
    an entry that is dropped was either unreadable or equal to the default the
    reader falls back to, so such a plan carries no set event at all.

    A row that holds the empty map is answered before the library is called: it
    is what a group reset writes and what a reader uses for a row that does not
    exist, so it already means "every arg at its default", and there is no
    entry to repair and none a writer would add.

    Args:
        task (str):
        group (str):
        model (type): msgspec Struct class of the group.
        old (bytes): Stored msgpack value. A value of any other type is answered
            by the library like a root error, i.e. the row is planned as the
            default row of the model, so a value no reader could use is replaced
            instead of being reported again on every pass.
        compact (bool): True to also plan a row that is valid but not written
            the way this model writes it. An entry the model does not declare
            counts here and not as a value error: it is dropped by the
            conversion, and nothing a reader sees moves.

    Returns:
        ConfigSweepEvent | None:
            None when the row needs no write: it is the empty map, or it is valid
            and already holds the bytes this model writes, or compaction is off
            and it holds no value the model rejected.
            An event with `new=None` when the row must not be written; its
            `errors` say why.
            An event with the bytes to write otherwise, and the set events that
            write would produce.
    """
    if old == b'\x80':
        # An empty map is how a group is reset, and it is also what a reader uses
        # for a row that does not exist: both mean "every arg at its default".
        # It is the terminal form of a row, so it is answered without the
        # library: there is nothing to validate and nothing a writer would add.
        return None
    # A value no msgpack decoder reads, such as a TEXT value in the blob column,
    # is the same kind of breakage as bytes that are not msgpack: the library
    # answers the root default for it, just as it does for any other root error.
    # Left unrepaired the row would report that error on every pass, so the plan
    # replaces it like any other broken row. A model that cannot be built from
    # defaults answers NODEFAULT below, and then there is nothing to write.
    obj, errors = load_msgpack_with_default(old, model)
    if not compact and not has_rejected_value(errors):
        # No value was rejected and the caller does not want the bytes cleaned
        # up: an arg the model does not declare is a compaction like an entry
        # restating a default, so a caller that only validates is done here
        return None
    if obj is NODEFAULT:
        # msgspecerror reports "no result" when the model, or a field inside it,
        # has no default to build: there is nothing to write, and a default row
        # would not even satisfy the model
        if not errors:
            return None
        return ConfigSweepEvent(task=task, group=group, model=model, old=old, errors=tuple(errors))
    try:
        new = msgpack_encode(obj)
    except ENCODE_ERRORS as e:
        # A field the encoder cannot write, e.g. a raw object: keep the row as
        # it is rather than failing the whole pass
        return ConfigSweepEvent(
            task=task, group=group, model=model, old=old,
            errors=tuple(errors) + (_reason(f'the validated row cannot be encoded: {e}'),))
    if new == old:
        # The stored row already is the row this model writes
        return None
    # What the write changes, read off the two payloads: the stored entries
    # against the entries the encoder wrote, both as plain maps. No field table
    # and no defaults, so a field stored under another name than its attribute
    # needs no special case, and an entry the model omits because it holds its
    # default is simply absent.
    # A TEXT value of the column is a value no decoder reads at all, so only a
    # bytes-like payload is decoded: anything else has nothing a page could show
    before = {}
    if isinstance(old, (bytes, bytearray, memoryview)):
        try:
            before = msgpack_decode(old)
        except DECODE_ERRORS:
            # A row that is not a map of entries has nothing a page could be showing
            before = {}
    if not isinstance(before, dict):
        before = {}
    # What the write changes, read off the two payloads. Only an entry the
    # written row holds can be an edit a page replays: an entry the new row
    # dropped was either a name the model no longer declares or a value restating
    # the default the reader falls back to, and a page has no value to show for
    # either. A row that is only rewritten therefore produces no event at all.
    set_events = tuple(
        ConfigSetEvent(task=task, group=group, arg=name, value=value)
        for name, value in msgpack_decode(new).items()
        if name not in before or before[name] != value
    )
    return ConfigSweepEvent(
        task=task, group=group, model=model, old=old, new=new, errors=tuple(errors), set_events=set_events)


class ConfigSweep:
    """
    One pass over one config database: scan it, then settle it in one lock.

    A pass covers every row the mod declares, not the rows of a single task: a
    config belongs to one mod, and whether a row is broken does not depend on
    which task asks. The model of a row is the one the task that declares it
    binds, so a group read by several tasks is still validated with its owner.

    The scan runs outside any transaction: one plain SELECT, then every stored
    row worth a write is planned. The settle phase is one ``BEGIN IMMEDIATE``
    for the whole config, writes and leftover deletions together. That one
    transaction is what makes a pass atomic: a reader never sees half of it, and
    a failure leaves every row holding the value it had.

    Attributes:
        mod (ModBase):
        config_name (str):
        clean (bool): True to delete the rows the mod no longer declares.
        compact (bool): True to rewrite a valid row stored the way an older
            model wrote it, i.e. to drop a deleted arg and an entry restating a
            default.
        plans (list[ConfigSweepEvent]): Rows worth a lock, filled by prepare().
            A row that cannot be written is already counted and reported there,
            so everything in this list has bytes to put in the database.
        orphans (list[ConfigRow]): Rows the scan found undeclared, in table
            order.
        scanned (int): Rows the pass saw.
        checked (int): Rows the pass checked: a model was resolved for the row,
            or it holds the empty map a group reset writes, which already means
            every arg at its default.
        validated (int): Rows written back to replace a value the model rejected.
        compacted (int): Rows written back only to drop bytes this model would
            not write.
        skipped (int): Rows the lock found nothing to do for: the row was gone,
            or what sits there now needs no write.
        replanned (int): Rows whose plan was rebuilt from the in-lock read.
        failed (int): Rows that could not be validated.
        removed (int): Leftovers deleted.
        events (list[ConfigSweepEvent]): One per row that was written, removed
            or failed, in the order the pass saw them. A row with nothing to do
            has no event: it is a count. What was written and what it changed is
            on those events, so the pass keeps no second copy.
    """

    def __init__(self, mod, config_name, clean=True, compact=True):
        """
        Args:
            mod (ModBase): The mod that owns the config, provides the index and
                models.
            config_name (str): Config database name.
            clean (bool): True to delete the rows the mod no longer declares.
            compact (bool): True to rewrite a valid row stored the way an older
                model wrote it, i.e. to drop a deleted arg and an entry restating
                a default.
        """
        self.mod = mod
        self.config_name = config_name
        self.clean = clean
        self.compact = compact
        self.table = AlasioConfigTable(config_name)
        self.plans = []
        self.orphans = []
        # The pass accumulates its outcome while it runs: a pass is one sweep,
        # so these are the only place the counts and the events of it live
        self.scanned = 0
        self.checked = 0
        self.validated = 0
        self.compacted = 0
        self.skipped = 0
        self.replanned = 0
        self.failed = 0
        self.removed = 0
        self.events = []
        self._prepared = False

    def run(self, rows=None):
        """
        Prepare the pass (unless it already is) and settle everything.

        Args:
            rows (dict[tuple[str, str], bytes] | None): Rows a caller already
                read, keyed by storage key. A worker holds exactly that snapshot
                in memory, so it hands it over instead of letting the pass query
                the table again.

        Returns:
            ConfigSweep: This pass, holding the whole outcome. A pass runs
                once: a second run() would count the same rows again.
        """
        if not self._prepared:
            self.prepare(rows)
        self.settle()
        return self

    def prepare(self, rows=None):
        """
        Read the table without a lock and plan every row worth a write.

        Everything this method can decide is decided here, including the rows
        that cannot be written: they are counted and reported now, so the write
        phase has nothing to classify and no row without bytes in `plans`.

        One walk over the stored rows decides everything a row is: a key the
        mod does not declare is a leftover, a key it declares with two models and
        a group whose model cannot be loaded are failures, and the rest is
        planned. The leftovers are only deleted by a caller that handed over a
        whole table and asked for cleanup; a snapshot collects the same list and
        drops it.

        A mod that declares no row at all (an index without a task, or one that
        could not be read) is answered before the walk: with no ref, every row
        would look like a leftover, and a pass that cannot tell one from a row it
        simply cannot check must not delete anything.

        Args:
            rows (dict[tuple[str, str], bytes] | None): The rows of the table, if
                the caller already read them. A snapshot carries no table row, so
                it is never cleaned: telling a leftover from a live row is the
                job of a scan, and the caller that has a snapshot never deletes.
        """
        self._prepared = True
        is_scan = rows is None
        if is_scan:
            rows = {(row.task, row.group): row.value for row in self.table.select()}
        self.scanned = len(rows)
        # Every key a reader can reach. A key declared with two models answers
        # the list of those declarations: it is still declared, so its row is
        # kept, but there is no one model to write it with
        refs = self.mod.get_sweep_refs()
        if not refs:
            # Nothing is declared, so nothing can be told from a leftover and
            # no row has a model to be planned with: the pass does nothing
            return
        orphans = []
        for (task, group), value in rows.items():
            ref = refs.get((task, group))
            if ref is None:
                # No task declares the key: a leftover
                orphans.append(ConfigRow(task=task, group=group, value=value))
                continue
            if value == b'\x80':
                # The empty map a group reset writes means every arg at its
                # default already, so the row is accepted and its model is not
                # even resolved. Writing it would create a setting nobody made
                self.checked += 1
                continue
            if isinstance(ref, list):
                # Declared with different models: there is no one model to write
                # the row with. A reader still uses it, so it stays where it is
                self.failed += 1
                self.events.append(ConfigSweepEvent(
                    task=task, group=group,
                    errors=(_reason('DataInconsistent: the row is declared with different models'),)))
                continue
            model = self.mod.get_group_model(file=ref.file, cls=ref.cls)
            if model is None:
                # The index declares the group, but the mod cannot produce its
                # model: the index and the models disagree, which is an error of
                # the generation, not a row a cleanup may delete
                self.failed += 1
                self.events.append(ConfigSweepEvent(
                    task=task, group=group,
                    errors=(_reason(
                        f'DataInconsistent: no model for group "{ref.cls}" in "{ref.file}"'),)))
                continue
            self.checked += 1
            plan = plan_group_validate(task, group, model, value, compact=self.compact)
            if plan is None:
                # Valid, and already stored the way this model writes it
                continue
            if plan.new is None:
                # It cannot be written: the reason is on the event, and a row
                # with nothing to write needs no lock to report
                self.failed += 1
                self.events.append(plan)
                continue
            self.plans.append(plan)
        if self.clean and is_scan:
            self.orphans = orphans

    def settle(self):
        """
        Settle every planned row and delete every leftover, in one transaction.

        The scan only decides which rows are worth a lock: every value is read
        again inside the transaction, and a row that changed since the scan is
        judged again from the bytes that are actually stored. Writes and
        deletions share the transaction, so a failure rolls the whole config
        back and the next pass sees exactly the rows this one did.

        What the transaction did is written onto the pass once it commits: a
        rolled-back pass reports the failure, never a write that did not land.
        """
        if not self.plans and not self.orphans:
            return
        try:
            self._settle_rows()
        finally:
            # The plans and the leftovers are the input of that transaction, not
            # a state of the pass: what it did is already on the counters and the
            # events. Keeping them would keep the bytes and the models of every
            # planned row alive for as long as the caller holds the pass
            self.plans = []
            self.orphans = []

    def _settle_rows(self):
        """
        Run the one transaction of this pass, then count what it settled.

        Called by settle() only, which drops the plans afterwards.

        Every row is settled into a record while the lock holds it, and the
        records are counted once the transaction is over. A record says what the
        lock made of one row; whether the transaction committed says whether
        that holds. So a rolled-back transaction needs no report of its own: the
        same records are counted with the bit that says their writes did not
        land.
        """
        done = []
        leftovers = []
        error = None
        try:
            with self.table.immediate_transaction() as c:
                for plan in self.plans:
                    done.append(self.settle_plan(c, plan))
                for row in self.orphans:
                    leftovers.append(self.settle_orphan(c, row))
        except Exception as e:
            # Nothing was written and nothing was deleted: the config still holds
            # every value it held before the transaction
            error = e
        self._count(done, leftovers, error)

    def _count(self, done, leftovers, error):
        """
        Fold the records of the transaction into the counters, and report them.

        What a row is follows from its record; whether that holds follows from
        whether the transaction committed. Only a row whose write the transaction
        took down with it changes what it is: a row the lock found nothing to do
        for is a skip either way, and a row no write can validate is a failure
        either way.

        Args:
            done (list): One record for every plan the lock settled, in plan
                order: a prefix of `plans`, each the return of settle_plan().
            leftovers (list): One record for every deletion the lock settled, in
                orphan order: a prefix of `orphans`, each the return of
                settle_orphan().
            error (Exception | None): What ended the transaction, None when it
                committed.
        """
        # The reason a write did not land, or None when it did. A rollback is
        # the only way a record can be a row that came back to the value it held
        reason = None if error is None else _reason(f'the transaction rolled back: {error}')
        for settled, replanned in done:
            if replanned:
                # The row no longer held the bytes of the scan, so the plan was
                # built from the value read under the lock
                self.replanned += 1
            if settled is None:
                # Nothing to do: the row was gone, or what sits there now needs
                # no write. Not a fact worth an event
                self.skipped += 1
                continue
            if settled.new is None:
                # No write was asked for, so the transaction has nothing to say
                # about this row: it is as unwritable after it as before
                self.failed += 1
                self.events.append(settled)
                continue
            if reason is not None:
                # The write was part of the transaction that rolled back, so the
                # row keeps the value it held: the report must not claim bytes
                # that never reached the config
                self.failed += 1
                self.events.append(replace(
                    settled, new=None, set_events=(), errors=settled.errors + (reason,)))
                continue
            # A row the library refused a value of is a validation; a row it
            # only had to rewrite into the bytes this model writes is a
            # compaction. An arg the model does not declare is the second kind:
            # it changes no value a reader sees. What it changed travels on the
            # event itself
            if settled.is_validation:
                self.validated += 1
            else:
                self.compacted += 1
            self.events.append(settled)
        if reason is not None:
            # A plan the transaction never reached still owes its write to the
            # config: the row holds the bytes the scan has not replaced
            self.failed += len(self.plans) - len(done)
            self.events.extend(
                replace(plan, new=None, set_events=(), errors=plan.errors + (reason,))
                for plan in self.plans[len(done):])
        for event in leftovers:
            if event is None:
                self.skipped += 1
                continue
            if reason is not None:
                self.failed += 1
                self.events.append(ConfigSweepEvent(
                    task=event.task, group=event.group, errors=(reason,)))
                continue
            self.removed += 1
            self.events.append(event)
        if reason is not None:
            # The deletions the transaction never reached left the rows in place
            self.failed += len(self.orphans) - len(leftovers)
            self.events.extend(
                ConfigSweepEvent(task=row.task, group=row.group, errors=(reason,))
                for row in self.orphans[len(leftovers):])

    def settle_plan(self, cursor, plan):
        """
        Settle one planned row inside the caller's transaction.

        The plan of the scan only says "this row is worth a lock". The value that
        is validated is the one read here: a row written between the scan and
        this call is planned again from the bytes that are actually stored, in
        the same transaction that then writes it.

        Args:
            cursor (SqlitePoolCursor): Cursor of the transaction that holds the
                lock.
            plan (ConfigSweepEvent): From the scan, never applied unchecked.

        Returns:
            tuple[ConfigSweepEvent | None, bool]: The event of the row that was
                written, or None when there was nothing to write, and True when
                the plan was rebuilt from the in-lock read.

        Raises:
            ConfigSweepError: The row did not hold the bytes just read, which
                means the transaction was not exclusive (a bug, not a race).
        """
        value = read_value(cursor, plan.task, plan.group)
        if value is None:
            # Nothing to write: the row was deleted between the scan and the lock
            return None, False
        replanned = False
        if value != plan.old:
            # The snapshot is stale. Rebuild the plan from the bytes that are
            # actually stored, in this same lock, and write before releasing it.
            fresh = plan_group_validate(plan.task, plan.group, plan.model, value, compact=self.compact)
            if fresh is None:
                return None, True
            if fresh.new is None:
                # Nothing this row can be written as: the model has no default to
                # build, or the value is not a blob at all. The scan reports the
                # same rows, but the row is judged again here because a writer
                # may have stored something else since
                return fresh, True
            plan = fresh
            replanned = True
        if not write_value(cursor, plan.task, plan.group, value, plan.new):
            raise ConfigSweepError(
                f'Row {plan.task}.{plan.group} did not hold the bytes read in the same transaction')
        return plan, replanned

    def settle_orphan(self, cursor, row):
        """
        Delete one leftover inside the caller's transaction.

        A leftover is deleted whatever it holds now. What made the row a
        leftover is its key: no task declares (task, group) any more, so no
        reader can reach the row and no value it holds can make it reachable.
        A writer that changed it after the scan changed a row nobody reads, so
        keeping it would only preserve bytes that are unreachable by
        construction.

        Args:
            cursor (SqlitePoolCursor): Cursor of the transaction that holds the
                lock.
            row (ConfigRow): Row of the scan.

        Returns:
            ConfigSweepEvent | None: Removal, or None when the row was already
                gone and there is nothing to report.

        Raises:
            ConfigSweepError: The delete matched no row although one was just
                read, which means the transaction was not exclusive (a bug).
        """
        if read_value(cursor, row.task, row.group) is None:
            return None
        if not delete_value(cursor, row.task, row.group):
            raise ConfigSweepError(
                f'Row {row.task}.{row.group} disappeared under the lock that just read it')
        return ConfigSweepEvent(task=row.task, group=row.group, removed=True)


def read_value(cursor, task, group):
    """
    Read the stored bytes of one row inside the caller's transaction.

    Args:
        cursor (SqlitePoolCursor): Cursor of the transaction that holds the lock,
            from AlasioTable.immediate_transaction().
        task (str):
        group (str):

    Returns:
        bytes | str | None: None when the row does not exist. A row whose column
            holds TEXT is returned as that text: the sweep replaces it like any
            other value no decoder reads.
    """
    sql = f'SELECT "value" FROM "{cursor.TABLE_NAME}" WHERE "task"=? AND "group"=?'
    row = cursor.execute(sql, (task, group)).fetchone()
    return None if row is None else row[0]


def write_value(cursor, task, group, old, new):
    """
    Replace the value of one row that still holds the bytes read under the lock.

    Args:
        cursor (SqlitePoolCursor): Cursor of the transaction that holds the lock.
        task (str):
        group (str):
        old (bytes | str): Value read in this transaction, whatever type the
            column holds.
        new (bytes): Value to write.

    Returns:
        bool: True when the row was replaced. False means the WHERE clause
            matched nothing: the lock was not exclusive. That is a bug, never a
            race.
    """
    sql = (f'UPDATE "{cursor.TABLE_NAME}" SET "value"=? '
           f'WHERE "task"=? AND "group"=? AND "value"=?')
    return cursor.execute(sql, (new, task, group, old)).rowcount > 0


def delete_value(cursor, task, group):
    """
    Delete one row by its key, whatever it holds.

    The key is the identity of a row: (task, group) is unique, so a delete of a
    row that was just read under the lock can only match that row. The value is
    deliberately not part of the condition: a leftover is unreachable because
    of its key, and a value written to it after the scan does not make it
    reachable again.

    Args:
        cursor (SqlitePoolCursor): Cursor of the transaction that holds the lock.
        task (str):
        group (str):

    Returns:
        bool: True when the row was deleted.
    """
    sql = f'DELETE FROM "{cursor.TABLE_NAME}" WHERE "task"=? AND "group"=?'
    return cursor.execute(sql, (task, group)).rowcount > 0


def _reason(message):
    """
    A reason this module had to state itself, in the shape of a library error.

    msgspecerror speaks for the value of a row; it says nothing about a model
    that cannot be built, a row that cannot be encoded, or a transaction that
    rolled back. Those are reported through the same list, so a reader of an
    event has one place to look for "why".

    Args:
        message (str):

    Returns:
        ErrorInfo: A root-level error, no location to point at.
    """
    return ErrorInfo(msg=message, type=ErrorType.INPUT_REJECTED, loc=(), ctx=ErrorCtx())
