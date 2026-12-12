"""
Run the config migration chain of a mod in a sandbox, for the tests of the mod.

The tool is a shell around the executor, not a second executor: it writes the
user data of an old config into the memory database ``:memory:``, runs
``ConfigMigrator.ensure()`` over the real version files, the real
``migrate.index.json`` and the real models, and reads the result back. Nothing
is mocked and no migration function is called directly: a shortcut like that
would skip the argument names, the storage keys, the dict every version hands
to the next one, the model validation and the end of the chain, which is where
the mistakes are.

Two facts shape the tool:

- a test of a mod states the data the scripts of the mod receive, and the
  scripts of the mod are written against the release of the library they ship
  with: a run starts with the chain of alasio at the target the mod declares,
  as if the library were as old as the mod and had already converted the data.
  A release of the library that ships a version file therefore changes no seed,
  no stored row and no log of a test of the mod. A test that has to see the
  chain of alasio run states the version it starts at,
  ``at_version(version, alasio_version=0)``.
- the executor never raises: a version whose function crashes or writes a
  value the model refuses is reported as a WARNING and skipped, and the chain
  still reaches its version. A test that only asserts the version would pass on
  a broken migration, so a run of the tool fails when the log holds a warning.
  A test that expects warnings turns the check off and asserts the captured
  log itself, see ``MigrateReport.capture``.
- a user may skip releases or upgrade release by release, and both paths must
  end with the same settings. A row that is not in the form the model writes
  is stored differently by the two paths, so every step is checked: after it,
  each declared row must survive one store unchanged (``on_step`` of the
  executor, which names the chain of the version it reports). The tool runs
  both paths on the seed of every run and compares the settings they end with,
  so a test of a version never states that check.

The tool also never answers a question the executor already answers: the keys a
chain of this run declares and the model of each of them are resolved there,
before it takes the lock, and handed to the observer with the rows of every
version. ``MigrateReport.models`` is that answer, so no part of the tool walks
``migrate.index.json`` or ``task.index.json`` to re-derive it - a second
opinion about what a chain declares would be a second thing to keep in sync
with the executor.

The tool only supports the memory database: every other name resolves to
``PROJECT_ROOT/config/<name>.db``, which is the config folder of the user. One
``:memory:`` database is shared by the process, so the tests that use the tool
must run one after another, the way pytest runs them by default; a tool test
cannot run while another test of the same process holds the memory database.
The database is dropped before and after every run, and the report carries a
snapshot, so it stays readable once the database is gone.

The tool is development-time code, like the generators it reuses: it is
imported by the tests of a mod, never by the runtime.

Usage:
    from alasio.testing.migrate import Migrate

    with Migrate.for_file(__file__, uppath=3) as migrate:
        migrate.seed('Main', 'Emotion', {'Mode': 'ignore'})
        report = migrate.run()
        assert report.effective('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
"""
from copy import deepcopy

import msgspec
from msgspec import NODEFAULT
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspec.structs import asdict
from msgspecerror import convert_with_default, load_msgpack_with_default

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ALASIO_CONFIG, ModEntry, ModEntryError
from alasio.config.migrate.runner import ConfigMigrator
from alasio.config.sweep.core import ConfigSweep
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.config_dev.migrate.discover import MIGRATE_FOLDER, discover_versions
from alasio.config_dev.migrate.gen import parse_migrate_funcs
from alasio.config_dev.parse.base import DefinitionError
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.ext.path.atomic import atomic_read_text
from alasio.logger import logger
from alasio.logger.utils import LOG_LEVELS

__all__ = ['Migrate', 'MigrateFailure', 'MigrateReport']

# The only database the tool runs on: a name that never resolves to a file of
# the user, see AlasioConfigDB.config_file()
MEMORY = ':memory:'

# Marker of a cached property that was not cached before a run lowered it
_UNSET = object()


def _migrate_funcs_signature(funcs):
    """
    The migration functions of a version, as a comparable signature.

    The name and the arguments of every function, in the order the file declares
    them: the index lists the functions in that order and the executor runs them
    in it, so a file whose functions moved is a stale index too.

    Args:
        funcs (list[MigrateFuncRef]): Functions of a version

    Returns:
        tuple: One (name, arguments) per function, the arguments sorted
    """
    return tuple((func.name, tuple(sorted(func.args.items()))) for func in funcs)


def _format_migrate_funcs(funcs):
    """
    The migration functions of a version, as one line of names and arguments.

    Args:
        funcs (list[MigrateFuncRef]): Functions of a version

    Returns:
        str: '[name(arg, arg), ...]'
    """
    return '[' + ', '.join(f'{func.name}({", ".join(func.args)})' for func in funcs) + ']'


class MigrateFailure(AssertionError):
    """
    Raised when a run of the migration chain breaks a contract of the tool.

    It is an AssertionError, so pytest reports it like any failed assertion
    and pytest.raises(AssertionError) catches it, while the module itself does
    not import pytest: the tool can be imported by a script that has none.

    Attributes:
        report (MigrateReport | None): The report of the run that failed, None
            when the failure happened before a run produced one.
    """

    def __init__(self, message, report=None):
        """
        Args:
            message (str): What the run violated, and the log that shows it
            report (MigrateReport | None): The report of the failed run.
                Defaults to None
        """
        super().__init__(message)
        self.report = report


def _store(row, model):
    """
    What the row would hold after one store of the runtime.

    A store is ``decode(encode(convert_with_default(row, model)))``: it drops an
    arg the model does not declare, drops an entry that restates the default of
    its arg and replaces a value the model refuses with the default. The
    conversion mutates the dict it is given, which is the row the chain hands
    on, so it is given a copy.

    Args:
        row (dict): The row as a version left it
        model (Type[Struct]): Validation model of the row

    Returns:
        tuple[dict | None, tuple[str, ...]]: The row a store would leave, None
            when there is nothing to store, and the messages of the errors the
            conversion reported.
    """
    obj, errors = convert_with_default(deepcopy(row), model)
    messages = tuple(error.msg for error in errors)
    if obj is NODEFAULT:
        return None, messages or ('the model has no default for a required field',)
    try:
        return msgpack_decode(msgpack_encode(obj)), messages
    except (msgspec.EncodeError, TypeError) as e:
        return None, messages + (f'the row the model writes cannot be encoded: {e}',)


class _StepObserver:
    """
    Assert after every version that the rows are still in the form a store leaves.

    The observer only records: it runs under the exclusive lock of the executor
    and must not raise there, because a raise would roll the transaction back
    and leave the caller without a report. The run fails on what it recorded
    once the report exists.

    A row is in the check list only when it was storable before the version
    that runs: the rows of the seed are checked first, so old data the chain is
    allowed to fix is not blamed on a step, and a row that becomes storable is
    added. A row that goes from storable to unstorable is reported once, at the
    version that broke it; the versions after it receive a row that already
    could not be stored by either path, so they are not the step to fix.

    The models of the rows are the ones the executor resolved before it took the
    lock, handed over with the rows of every version: the tool never resolves a
    storage key to a model itself, and it does not re-derive the keys a chain
    declares from the index either.

    Attributes:
        models (dict | None): Storage key -> model, the answer of the executor
            for the chain it ran. None until a version ran
        broken (list): One entry per row that a version made unstorable:
            (chain, version, (task, group), row, errors).
    """

    def __init__(self, seeded):
        """
        Args:
            seeded (dict): Storage key -> raw msgpack payload, the rows the run
                starts from
        """
        self._seeded = seeded
        self._canonical = None
        self.models = None
        self.broken = []

    def observe(self, chain, version, values, models):
        """
        Check the rows of one version, recording what cannot be stored.

        Args:
            chain (str): Owner of the chain, "alasio" or the name of the mod
            version (int): Version that just ran
            values (dict[tuple[str, str], dict]): The rows of the chain
            models (dict[tuple[str, str], Type[Struct] | None]): Validation
                model of every declared row
        """
        if self._canonical is None:
            # The first version already changed the rows it was given, so the
            # list of rows that were storable before the run is built from the
            # seed, with the models the executor resolved for this chain
            self.models = models
            self._canonical = self._seeded_canonical(models)
        for key, row in values.items():
            model = models.get(key)
            if model is None:
                # No model means no conversion: a store is the identity here
                continue
            stored, errors = _store(row, model)
            if stored == row:
                self._canonical.add(key)
                continue
            if key not in self._canonical:
                # Already unstorable when this version received it: the step
                # that ran is not the one that introduced the difference
                continue
            self._canonical.discard(key)
            self.broken.append((chain, version, key, deepcopy(row), errors))

    def _seeded_canonical(self, models):
        """
        The seeded keys whose row already survives one store unchanged.

        Args:
            models (dict): Storage key -> model, from the executor

        Returns:
            set: Storage keys of the seed that are in the form the model writes
        """
        canonical = set()
        for key, payload in self._seeded.items():
            model = models.get(key)
            if model is None:
                # No model of this chain converts the row, so a store is the
                # identity: either no version declares the key, or the task
                # index no longer holds a group for it
                canonical.add(key)
                continue
            try:
                row = msgpack_decode(payload)
            except (msgspec.DecodeError, TypeError, UnicodeDecodeError):
                # The executor reads it as an empty row and warns; a row it
                # cannot read is not in the form this model writes
                continue
            if not isinstance(row, dict):
                continue
            stored, _errors = _store(row, model)
            if stored == row:
                canonical.add(key)
        return canonical

    def unstorable_message(self):
        """
        The failure message of the per-step check.

        The two chains are numbered on their own, so a version is named with the
        chain that ran it: the header names the chain and version of the first
        broken row, and a row of the other chain is labelled with its own. A row
        of the chain of the header keeps the short label, the header already
        names it.

        Returns:
            str: The message, naming the first chain and version that broke a
                row and every row it broke, empty without a broken row
        """
        if not self.broken:
            return ''
        chain, version = self.broken[0][:2]
        lines = [f'{chain}: v{version} left a declared row unstorable', '']
        for step_chain, step_version, key, row, errors in self.broken:
            reason = '; '.join(errors) or 'a store would write the row differently'
            label = f'v{step_version}' if step_chain == chain else f'{step_chain} v{step_version}'
            lines.append(f'  {key[0]}.{key[1]}')
            lines.append(f'    after {label} ({row!r}): {reason}')
        lines.extend([
            '',
            '  a store here would hand the next version a different row than a run that kept going',
        ])
        return '\n'.join(lines)


class MigrateReport:
    """
    What one run of the chain produced, read from a snapshot of the database.

    The report is built from the rows and the version record read after the
    run, so it does not hold a connection and survives the drop of the memory
    database. ``sweep`` is the one pass of ``ConfigSweep`` the tool ran over
    the snapshot after it was taken: the scan may write and delete rows, and
    the report describes the output of the migration, not of the scan.

    Attributes:
        result (ConfigMigrationResult): The return of the run, the result of
            the one-shot pass the report describes
        stages (Tuple[ConfigMigrationResult, ...]): One entry per ``ensure()``
            the run made: ``(result,)`` without the upgrade path check, the
            stepwise stages followed by the one-shot last with it
        capture (CaptureWriter): The logger capture of the run, readable after
            the run ended
        record (ConfigVersion | None): The version record of the config after
            the run, None without a record
        rows (Dict[Tuple[str, str], ConfigRow]): Every row of the config,
            (task, group) -> row
        models (Dict[Tuple[str, str], Any]): Storage key -> model, the rows the
            chain of this run declares and the executor resolved them with. A
            key mapped to None is declared by the chain but the task index of
            the mod no longer holds a group for it: a release removed it, and
            its row is a leftover
        sweep (ConfigSweep): The scan of the snapshot
    """

    def __init__(self, mod, result, stages, capture, record, rows, models):
        """
        Args:
            mod (ModBase): The mod under test
            result (ConfigMigrationResult): The result of the last run
            stages (tuple): The results of every run of this report
            capture (CaptureWriter): The capture of the last run
            record (ConfigVersion | None): The version record after the run
            rows (dict): The snapshot of the table
            models (dict): Storage key -> model, from the executor
        """
        self._mod = mod
        self.result = result
        self.stages = tuple(stages)
        self.capture = capture
        self.record = record
        self.rows = rows
        self.models = dict(models)
        self.sweep = None
        # Set by Migrate.run(), read by the assertions of the run
        self._observer = None

    def get_version(self):
        """
        Returns:
            int | None: Mod version the config records, None without a record
        """
        return self.record.version if self.record is not None else None

    def get_alasio_version(self):
        """
        Returns:
            int | None: Alasio version the config records, None without a record
        """
        return self.record.alasio_version if self.record is not None else None

    def row(self, task, group):
        """
        Args:
            task (str): Owner task of the row
            group (str): Group of the row

        Returns:
            ConfigRow | None: The stored row, None when the config holds no row
                for that key. An empty group has a row whose value is b'\\x80',
                which is not the same as no row over the read path
        """
        return self.rows.get((task, group))

    def value(self, task, group):
        """
        The stored setting of a row, decoded from its msgpack payload.

        Args:
            task (str): Owner task of the row
            group (str): Group of the row

        Returns:
            dict | None: The dict the row holds, None when the config holds no
                row for that key

        Raises:
            MigrateFailure: The stored payload is not a value this tool decodes
        """
        row = self.row(task, group)
        if row is None:
            return None
        try:
            return msgpack_decode(row.value)
        except (msgspec.DecodeError, TypeError, UnicodeDecodeError) as e:
            raise MigrateFailure(
                f'{task}.{group} is stored as bytes that are not readable: {e}; '
                f'read report.row({task!r}, {group!r}).value for the raw payload') from None

    def values(self):
        """
        Returns:
            Dict[Tuple[str, str], dict]: The decoded setting of every row
        """
        return {key: self.value(*key) for key in self.rows}

    def effective(self, task, group):
        """
        The settings a user sees: the stored row plus the defaults of the model.

        The row is read with the same call the read path uses, so a key that
        the writer omitted because it holds its default and a key that holds it
        are answered the same value. An empty or missing row is every field at
        its default.

        Args:
            task (str): Owner task of the row
            group (str): Group of the row

        Returns:
            dict: Every field of the group, the stored values over the defaults

        Raises:
            MigrateFailure: A version of this run does not declare the key, the
                task index no longer holds a group for it, or the stored value
                is one the model rejects. The chain end already guarantees a
                readable value, so a rejection here means someone wrote the
                database outside the chain
        """
        model = self.models.get((task, group))
        if model is None:
            if (task, group) in self.models:
                raise MigrateFailure(
                    f'{task}.{group} is declared by a version of this run, but the task index of '
                    f'"{self._mod.name}" no longer holds a group for it: a release removed the '
                    f'group, and its row is a leftover')
            raise MigrateFailure(
                f'{task}.{group} is not declared by the versions this run ran, so no model of it '
                f'reads the row')
        row = self.row(task, group)
        payload = row.value if row is not None else b'\x80'
        try:
            obj, errors = load_msgpack_with_default(payload, model)
        except (TypeError, UnicodeDecodeError) as e:
            raise MigrateFailure(
                f'{task}.{group} is stored as a value that is not msgpack: {e}; '
                f'read report.row({task!r}, {group!r}).value for the raw payload') from None
        if obj is NODEFAULT:
            raise MigrateFailure(
                f'{task}.{group} cannot be read as "{model.__name__}": the model has no '
                f'default for a required field')
        if errors:
            messages = '; '.join(error.msg for error in errors)
            raise MigrateFailure(
                f'{task}.{group} holds a value "{model.__name__}" rejects: {messages}')
        return asdict(obj)

    def assert_conforms(self):
        """
        Check that every row the migration owns conforms to the current models.

        A row the migration owns is one a version of this run declares and the
        task index still holds a group for, both of which are on ``models``: a
        key mapped to None is a row no model owns, and it is not a migration
        failure that the sweep scan deletes it as a leftover.

        The check is the one of the sweep scan, not a second opinion: a row the
        scan could not write, and a row it wrote because the model rejected its
        value, are failures when the chain declared that row. A rewritten row the
        chain does not declare is old user data the runtime sweep owns; the full
        counts and events stay on ``sweep``, so a caller that wants the whole
        config clean can assert ``report.sweep.validated == 0`` itself.

        A declared row the chain end compacted is not a failure here, and the
        scan cannot see it: the chain end already wrote the row the model writes,
        so the snapshot the scan reads holds the compacted form. An entry that
        restates its default and an arg the model no longer declares change no
        value a reader sees. The write a version made and the chain end then
        dropped is visible only while the chain runs, so the per-step observer
        owns it: a version that turns a row a store would keep into one a store
        would rewrite fails the run there, naming the version. A row the seed
        already brought in as non-canonical is the old data of the test, not a
        fault of any step: ``_StepObserver`` excuses it, and the comparison of
        the two upgrade paths still catches a version that reads the difference.

        Raises:
            MigrateFailure: A row could not be written, or a declared row held
                a value the model rejects
        """
        sweep = self.sweep
        if sweep is None:
            raise MigrateFailure(f'{self._mod.name}: the report holds no sweep scan')
        if sweep.failed:
            rows = ', '.join(
                f'{event.task}.{event.group}'
                for event in sweep.events
                if event.new is None and not event.removed)
            raise MigrateFailure(
                f'{self._mod.name}: the sweep scan failed on {sweep.failed} row(s): {rows}')
        touched = [
            event
            for event in sweep.events
            if event.new is not None and event.is_validation
            and self.models.get((event.task, event.group)) is not None
        ]
        if touched:
            lines = '\n'.join(f'  {event.format_line(MEMORY)}' for event in touched)
            raise MigrateFailure(
                f'{self._mod.name}: the chain wrote a value the model rejects\n\n{lines}')


class Migrate:
    """
    The sandbox of one mod: seed an old config, run its chain, read the result.

    Attributes:
        mod (ModBase): The mod under test
        check_generation (bool): True to check the generated files against the
            version files, once per mod, before the first run
        version (int): Version the next run starts at, see at_version()
        alasio_version (int): Alasio version the next run starts at, the target
            the mod declares by default, see at_version()
        declared_target (int): Version the declaration of the mod states, read
            once at construction, so lowering the version of a stage does not
            make the next generation check call it stale
    """

    # The generation check of every mod of the process, key: root of the mod,
    # value: (declared target, declared alasio target) the check passed at.
    # Neither generated file changes while a session of the tests of a mod runs,
    # so every tool of that mod reuses the answer instead of reading the version
    # files again. It is a class attribute rather than state on the mod: the mod
    # is the object under test, it carries nothing of the tool.
    _generation_checked = {}

    def __init__(self, mod, *, check_generation=True):
        """
        Args:
            mod (ModBase): The mod under test, usually ``Mod(ModEntry(root))``
            check_generation (bool): Check that the generated files agree with
                the version files before the first run, once per mod. Defaults
                to True; False is for the tests of this tool that declare a
                chain in memory and have no version files to match

        Raises:
            MigrateFailure: The folder of the mod declares no readable entry
        """
        self.mod = mod
        self.check_generation = check_generation
        self.version = 0
        self._seeded = {}
        try:
            self.declared_target = mod.config_version
            # The tests of a mod assume the library is the release in use: a
            # config a test states has already been through the chain of alasio
            # of that release, so a library release does not change the log of a
            # test of the mod. A test that needs the chain of alasio to run
            # states the version it starts at with at_version().
            self.alasio_version = mod.alasio_config_version
        except (FileNotFoundError, ModEntryError) as e:
            raise MigrateFailure(
                f'"{mod.root}" does not declare a readable mod entry: {e}; '
                f'run the config generator of the mod (e.g. python -m module.config.gen)') from None

    @classmethod
    def for_root(cls, root, **kwargs):
        """
        The tool of the mod whose root is `root`.

        Args:
            root (str): Root folder of the mod
            **kwargs: Passed to the constructor

        Returns:
            Migrate:
        """
        return cls(Mod(ModEntry.create(root, uppath=0)), **kwargs)

    @classmethod
    def clear_generation_checks(cls):
        """
        Forget the generation check of every mod of the process.

        The check is kept per mod for the whole process, see
        ``_generation_checked``. A caller that changes the generated files or the
        version files after a check passed calls this, so the next run reads them
        again: the tests of the tool itself do it before every test.
        """
        cls._generation_checked.clear()

    @classmethod
    def for_file(cls, path, uppath, **kwargs):
        """
        The tool of the mod that holds `path`, `uppath` levels below its root.

        Args:
            path (str): A file or folder of the mod, usually __file__
            uppath (int): Levels from path up to the root of the mod
            **kwargs: Passed to the constructor

        Returns:
            Migrate:
        """
        return cls(Mod(ModEntry.create(path, uppath=uppath)), **kwargs)

    def __enter__(self):
        """
        Clear the memory database, so data left by a crashed test cannot leak in.

        Returns:
            Migrate: This tool
        """
        SQLITE_POOL.delete_file(MEMORY)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """
        Drop the memory database of the test.
        """
        SQLITE_POOL.delete_file(MEMORY)

    def at_version(self, version, alasio_version=None):
        """
        Set the versions the next run starts at.

        Nothing is written here: the versions and the seeded rows are written
        at the start of run(), so one tool can run the same seed from different
        starting versions without inheriting data of the run before.

        Args:
            version (int): Mod version the config is at
            alasio_version (int): Alasio version the config is at. Defaults to
                the target of the library the mod declares, the release in use:
                its chain has already run, so a test of the mod is not affected
                by a library release

        Returns:
            Migrate: This tool
        """
        self.version = version
        if alasio_version is not None:
            self.alasio_version = alasio_version
        return self

    def seed(self, task, group, value):
        """
        Seed one row with a setting, written the way the runtime writes a row.

        The value is the dict a user config holds, not an effective value: a key
        that equals the default of the old model is not in the row (the writers
        omit it), and 'not in the row' is what the migration functions of a mod
        must handle. Seeding the same key twice keeps the second value.

        Args:
            task (str): Owner task of the row
            group (str): Group of the row
            value (dict): The stored setting

        Returns:
            Migrate: This tool

        Raises:
            MigrateFailure: The value cannot be encoded as msgpack
        """
        try:
            payload = msgpack_encode(value)
        except (msgspec.EncodeError, TypeError) as e:
            raise MigrateFailure(f'cannot encode the seed of {task}.{group}: {e}') from None
        self._seeded[(task, group)] = payload
        return self

    def seed_raw(self, task, group, payload):
        """
        Seed one row with the exact bytes of a stored value.

        Use it for data no writer produced: bytes a decoder cannot read, a
        value that is not a map, or a row written by an old model whose shape
        no current model writes.

        Args:
            task (str): Owner task of the row
            group (str): Group of the row
            payload (bytes): Raw msgpack payload of the row

        Returns:
            Migrate: This tool
        """
        self._seeded[(task, group)] = bytes(payload)
        return self

    def run(self, *, check_warnings=True, allow_incomplete=False, role='backend', check_paths=True):
        """
        Seed the config, run the chain and check what it produced.

        The checks are: the generated index matches the version folder; the
        start version is below the target; the run logs no warning (unless
        check_warnings is False); every declared row survives one store after
        every version; every version of the chain ran (unless allow_incomplete);
        the version record agrees with the result and with the mod; the sweep
        scan finds no row the migration broke; and the two upgrade paths of the
        seed end with the same settings (unless check_paths is False).

        The path check is the one a test of a version would otherwise write by
        hand, and it grows with the chain: a user upgrades release by release,
        with a store between the versions, or skips releases and upgrades in one
        transaction, and the settings the two paths end with must be equal.
        Every seed a test states is walked both ways, so no test has to restate
        the check when a version is added. The cost is one ``ensure()`` per
        version plus one per run.

        Args:
            check_warnings (bool): Fail on any log entry at WARNING or above.
                Defaults to True; False for a test that expects a warning and
                asserts the captured log itself
            allow_incomplete (bool): Accept a chain whose versions did not all
                run, a version that failed or could not load. Defaults to False
            role (str): Process role the models and version files load with,
                ``backend`` (default) or ``worker``
            check_paths (bool): Walk the seed one release at a time and compare
                it with the one-shot run. Defaults to True; False is for a test
                that states what the one-shot path does with a seed a store
                rewrites, which the comparison reports as a difference

        Returns:
            MigrateReport: The result of the run, its log and a snapshot

        Raises:
            MigrateFailure: The generated index is stale, the versions are
                unusable, or the run broke one of the checks above
        """
        if role not in ('backend', 'worker'):
            raise MigrateFailure(f'the role must be "backend" or "worker", got {role!r}')

        if self.check_generation:
            self._ensure_generation()

        target = self.mod.config_version
        start = self.version
        self._check_start(start, self.alasio_version, target, self.mod.alasio_config_version)

        report = self._run_pass(start, self.alasio_version, self._seeded, role)
        self._check_report(
            report, check_warnings=check_warnings, allow_incomplete=allow_incomplete,
            start=start, target=target)
        if check_paths:
            stepwise, stages = self._run_stepwise(
                start, target, role,
                check_warnings=check_warnings, allow_incomplete=allow_incomplete)
            # The stage reports resolved the keys of their own version only; the
            # one-shot resolved every key of the chain, so it answers the model
            # both passes are compared with
            stepwise.models = dict(report.models)
            report.stages = (*stages, report.result)
            self._check_paths(stepwise, report, start, target)
        return report

    def _run_stepwise(self, start, target, role, check_warnings, allow_incomplete):
        """
        Upgrade the seed release by release, with a store between the versions.

        Each stage is the state a real user is in at that release: the rows the
        stage read back are the seed of the next one. A stage passes the same
        checks as the one-shot run, because a row the next store rewrites is a
        failure of the step that wrote it, not of the comparison at the end of
        the chain.

        Args:
            start (int): Mod version the config is at
            target (int): Version of the mod chain
            role (str): Process role the models and version files load with
            check_warnings (bool): True to fail a stage on a warning
            allow_incomplete (bool): True to accept a stage whose version failed

        Returns:
            tuple: The report of the last stage and the results of every stage
        """
        version = start
        alasio_version = self.alasio_version
        rows = dict(self._seeded)
        stages = []
        stepwise = None
        # The target is lowered to the stage being run, the declaration is not:
        # the generation check read it once, and a stage must not look stale for
        # being at the version it stops at
        previous = cached_property.get(self.mod, 'config_version', _UNSET)
        try:
            for stage_target in range(start + 1, target + 1):
                cached_property.set(self.mod, 'config_version', stage_target)
                report = self._run_pass(version, alasio_version, rows, role)
                self._check_report(
                    report, check_warnings=check_warnings, allow_incomplete=allow_incomplete,
                    start=version, target=stage_target)
                stages.append(report.result)
                version = report.get_version()
                alasio_version = report.get_alasio_version()
                rows = {key: row.value for key, row in report.rows.items()}
                stepwise = report
        finally:
            if previous is _UNSET:
                cached_property.pop(self.mod, 'config_version')
            else:
                cached_property.set(self.mod, 'config_version', previous)
        return stepwise, tuple(stages)

    def _run_pass(self, version, alasio_version, seeded, role):
        """
        Seed the sandbox and run one pass of the chains.

        Args:
            version (int): Mod version the config is at
            alasio_version (int): Alasio version the config is at
            seeded (dict): key: (task, group), value: raw msgpack payload
            role (str): Process role the models and version files load with

        Returns:
            MigrateReport: The report of the pass, not checked
        """
        SQLITE_POOL.delete_file(MEMORY)
        try:
            key_table = AlasioKeyTable(MEMORY)
            key_table.mod_set(self.mod.name)
            key_table.config_version_set(ConfigVersion(
                mod=self.mod.name, version=version, alasio_version=alasio_version))
            if seeded:
                AlasioConfigTable(MEMORY).upsert_row(
                    [
                        ConfigRow(task=task, group=group, value=payload)
                        for (task, group), payload in seeded.items()
                    ],
                    conflicts=('task', 'group'), updates='value')

            # The observer receives the models the executor resolved for this
            # chain, and builds the list of rows that are storable before the
            # run from the seed: a row the chain was handed already unstorable is
            # not blamed on the step that runs
            observer = _StepObserver(seeded)

            old_role = env.PROCESS_ROLE
            old_level = logger._level
            env.PROCESS_ROLE = role
            # A conftest may raise the level above WARNING, which would hide the
            # only failure signal the executor has
            logger.set_level(min(old_level, LOG_LEVELS['INFO']))
            try:
                with logger.mock_capture_writer() as capture:
                    result = ConfigMigrator(
                        self.mod, MEMORY, on_step=observer.observe).ensure()
            finally:
                env.PROCESS_ROLE = old_role
                logger.set_level(old_level)

            rows = {
                (row.task, row.group): row
                for row in AlasioConfigTable(MEMORY).select()
            }
            record = AlasioKeyTable(MEMORY).config_version_get()
            report = MigrateReport(
                self.mod, result, (result,), capture, record, rows, observer.models or {})
            report._observer = observer
            # The scan runs after the snapshot: what it writes and deletes does
            # not reach the report, which describes the output of the chain
            report.sweep = ConfigSweep(self.mod, MEMORY, clean=True, compact=False).run()
        finally:
            SQLITE_POOL.delete_file(MEMORY)
        return report

    def _check_start(self, start, alasio_version, target, alasio_target):
        """
        Check the versions a run starts at against the chains.

        The tool tests the chain of a mod. A config already at the target of the
        mod has no version for a test of the mod to check, and a chain of alasio
        alone is tested by the tests of alasio, not here, so a start that equals
        the target is refused even when the chain of alasio has work.

        Args:
            start (int): Mod version the run starts at
            alasio_version (int): Alasio version the run starts at
            target (int): Version of the mod chain
            alasio_target (int): Version of the chain of alasio

        Raises:
            MigrateFailure: A version is negative, ahead of its chain, or the
                start already is the target
        """
        if start < 0:
            raise MigrateFailure(
                f'{self.mod.name}: the start version {start} is negative, nothing can run')
        if alasio_version < 0:
            raise MigrateFailure(
                f'{self.mod.name}: the start alasio version {alasio_version} is negative, '
                f'nothing can run')
        if start > target:
            raise MigrateFailure(
                f'{self.mod.name}: the start version {start} is ahead of the chain at {target}, '
                f'nothing can run')
        if start == target:
            raise MigrateFailure(
                f'{self.mod.name}: nothing to run: the start version equals the target {target}; '
                f'use at_version({target - 1}) or lower')
        if alasio_version > alasio_target:
            raise MigrateFailure(
                f'{self.mod.name}: the start alasio version {alasio_version} is ahead of the '
                f'chain of alasio at {alasio_target}, nothing can run')

    def _check_report(self, report, check_warnings, allow_incomplete, start, target):
        """
        Run the assertions of run() over the report of a finished run.

        Args:
            report (MigrateReport): The report to check
            check_warnings (bool): True to fail on a warning
            allow_incomplete (bool): True to accept a chain whose versions did
                not all run
            start (int): Version the run started at
            target (int): Version the run had to reach

        Raises:
            MigrateFailure: One of the checks does not hold
        """
        if check_warnings:
            count = report.capture.count_warning()
            if count:
                raise MigrateFailure(
                    self._warning_message(report, count, start, target), report)

        observer = report._observer
        if observer is not None and observer.broken:
            raise MigrateFailure(observer.unstorable_message(), report)

        result = report.result
        version = result.version
        expected = tuple(range(start + 1, target + 1))
        if not allow_incomplete and (version.to_version != target or version.runs != expected):
            ran = sorted(version.runs)
            missing = [entry for entry in expected if entry not in version.runs]
            raise MigrateFailure(
                f'{self.mod.name}: the run ended at v{version.to_version} instead of v{target} '
                f'(the chain ran {ran} of {list(expected)}, missing {missing}): '
                f'the version failed or could not load, the reason is in the log',
                report)

        if report.record is None:
            raise MigrateFailure(
                f'{self.mod.name}: the run left no version record, the chain did not stamp its '
                f'result', report)
        if report.record.mod != self.mod.name:
            raise MigrateFailure(
                f'{self.mod.name}: the version record names mod "{report.record.mod}" instead',
                report)
        if report.record.version != version.to_version:
            raise MigrateFailure(
                f'{self.mod.name}: the version record is at v{report.record.version} while the '
                f'run ended at v{version.to_version}', report)
        if version.to_version == target:
            target_alasio = self.mod.alasio_config_version
            if report.record.alasio_version != target_alasio:
                raise MigrateFailure(
                    f'{self.mod.name}: the version record is at alasio v'
                    f'{report.record.alasio_version} instead of v{target_alasio}', report)

        report.assert_conforms()

    def _warning_message(self, report, count, start, target):
        """
        The failure message of the warning check: the warnings, then the log.

        Args:
            report (MigrateReport): The report of the run
            count (int): Number of entries at WARNING or above
            start (int): Version the run started at
            target (int): Version the run had to reach

        Returns:
            str: The message
        """
        warnings = [
            f"{event.get('l', 'WARNING')} | {event.get('m', '')}"
            for event in report.capture.backend.logs
            if LOG_LEVELS.get(event.get('l'), 0) >= LOG_LEVELS['WARNING']
        ]
        lines = [
            f'{self.mod.name}: {count} warning{"s" if count != 1 else ""} '
            f'during v{start} -> v{target}',
            '',
        ]
        lines.extend(f'  {warning}' for warning in warnings)
        lines.extend(['', '--- full log ---', report.capture.concat().rstrip('\n')])
        return '\n'.join(lines)

    def _check_paths(self, stepwise, one_shot, start, target):
        """
        Compare the settings the two passes end with, argument by argument.

        Only the effective values are compared: the stored rows may differ
        between the passes for reasons a user cannot see (an empty group may
        have a row on one path and none on the other).

        Args:
            stepwise (MigrateReport): The report of the last stepwise stage
            one_shot (MigrateReport): The report of the one-shot pass
            start (int): Version both passes started at
            target (int): Version both passes had to reach

        Raises:
            MigrateFailure: The two passes end with different settings
        """
        differences = []
        for (task, group), model in sorted(one_shot.models.items()):
            if model is None:
                # No group of the index declares the key any more, so no reader
                # answers a setting for it and there is nothing to compare
                continue
            before = stepwise.effective(task, group)
            after = one_shot.effective(task, group)
            for arg in sorted(set(before) | set(after)):
                if before.get(arg) != after.get(arg):
                    differences.append((task, group, arg, before.get(arg), after.get(arg)))
        if not differences:
            return
        lines = [f'{self.mod.name}: the upgrade path changes the result', '']
        for task, group, arg, stepwise_value, one_shot_value in differences:
            lines.append(f'  {task}.{group}.{arg}')
            lines.append(f'    one shot v{start} -> v{target}: {one_shot_value!r}')
            lines.append(f'    step by step v{start} -> v{target}: {stepwise_value!r}')
        raise MigrateFailure('\n'.join(lines), one_shot)

    def _ensure_generation(self):
        """
        Check that the generated files agree with the version files of the mod.

        The check reads the migration folder, the index and every version file,
        and none of them changes while a session of the tests of a mod runs, so
        the answer is kept per mod in ``_generation_checked`` and every tool of
        that mod reuses it. A caller that changes the files after a check passed
        calls ``clear_generation_checks()``.

        What is checked, and the failure each check rules out:

        - the migration folder holds the chain the declaration names: a version
          file added without regenerating makes the declaration name an old
          target, and the run reports "nothing to run" although the version the
          author wrote is right;
        - the index lists every version of the chain;
        - the index lists the functions of every version file, with their
          arguments and in their order: a function added to a released file and
          not regenerated is not in the index, and the executor never runs it;
        - the declaration names the chain of alasio the installed library ships:
          a library release that ships a version file needs the generation of
          the mod.

        Raises:
            MigrateFailure: One of the checks does not hold
        """
        checked = (self.declared_target, self.mod.alasio_config_version)
        if self._generation_checked.get(self.mod.root) == checked:
            return

        folder = self.mod.path_config.joinpath(MIGRATE_FOLDER)
        try:
            target, _steps = discover_versions(folder)
        except DefinitionError as e:
            raise MigrateFailure(
                f'{self.mod.name}: the config migration chain cannot run, "{e}"; '
                f'the runtime refuses it too') from None
        declared = self.declared_target
        if target != declared:
            raise MigrateFailure(
                f'the generated config of "{self.mod.name}" is stale: the migration folder holds '
                f'v{target}, mod_entry.yaml declares v{declared}; run the config generator of '
                f'the mod (e.g. python -m module.config.gen)')
        index = self.mod.migrate_index_data()
        missing = [version for version in range(1, declared + 1) if str(version) not in index]
        if missing:
            raise MigrateFailure(
                f'migrate.index.json of "{self.mod.name}" is stale: missing {missing}; '
                f'run the config generator of the mod')
        for version in range(1, declared + 1):
            self._check_version_file(index[str(version)])

        library = env.ALASIO_ROOT.joinpath(f'{ALASIO_CONFIG}/{MIGRATE_FOLDER}')
        try:
            library_target, _steps = discover_versions(library)
        except DefinitionError as e:
            raise MigrateFailure(
                f'{self.mod.name}: the config migration chain of alasio cannot run, "{e}"; '
                f'the runtime refuses it too') from None
        declared_alasio = self.mod.alasio_config_version
        if library_target != declared_alasio:
            raise MigrateFailure(
                f'the generated config of "{self.mod.name}" is stale: alasio ships the config '
                f'migration chain at v{library_target}, mod_entry.yaml declares alasio '
                f'v{declared_alasio}; run the config generator of the mod '
                f'(e.g. python -m module.config.gen)')

        self._generation_checked[self.mod.root] = (declared, declared_alasio)

    def _check_version_file(self, ref):
        """
        Check that the index entry of one version lists the functions of its file.

        Args:
            ref (MigrateFileRef): Entry of the version in migrate.index.json

        Raises:
            MigrateFailure: The file cannot be read, the functions it declares
                break the contract, or they are not the ones the index lists
        """
        file = self.mod.resolve_config_path(ref.file)
        try:
            source = atomic_read_text(file)
        except (OSError, UnicodeDecodeError) as e:
            raise MigrateFailure(
                f'migrate.index.json of "{self.mod.name}" is stale: "{ref.file}" cannot be read, '
                f'{e}; run the config generator of the mod') from None
        try:
            funcs = parse_migrate_funcs(source, file=ref.file)
        except DefinitionError as e:
            raise MigrateFailure(
                f'{self.mod.name}: the migration functions of "{ref.file}" cannot be read, '
                f'"{e}"; run the config generator of the mod') from None
        if _migrate_funcs_signature(funcs) != _migrate_funcs_signature(ref.func):
            raise MigrateFailure(
                f'migrate.index.json of "{self.mod.name}" is stale: {ref.file} declares '
                f'{_format_migrate_funcs(funcs)} but the index lists '
                f'{_format_migrate_funcs(ref.func)}; run the config generator of the mod')
