import sqlite3
import time
from copy import deepcopy

import msgspec
from msgspec import NODEFAULT
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspecerror import convert_with_default

from alasio.config.entry.mod_base import ModBase
from alasio.config.entry.mod_entry import ModEntry
from alasio.config.migrate.model import ConfigMigrationResult
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.ext.cache import cached_property
from alasio.ext.deep import OP_DEL, deep_iter_patch
from alasio.logger import logger
from alasio.logger.utils import stringify_event


class _State:
    """
    What the key table says about a config that still has versions to run.

    Attributes:
        applied (int): Version of the mod chain the user data is at
        alasio_applied (int): Version of the alasio chain the user data is at
    """
    __slots__ = ('applied', 'alasio_applied')

    def __init__(self, applied, alasio_applied):
        self.applied = applied
        self.alasio_applied = alasio_applied


class _KeyRef(msgspec.Struct):
    """
    The storage key of a row, in the shape AlasioConfigTable.read_rows() takes.
    """
    task: str
    group: str


def body_started(error, func):
    """
    Whether a TypeError raised by calling `func` comes from the body of `func`.

    A call whose arguments do not fit the signature raises in the frame of the
    caller: the function is never entered, so the traceback holds no frame of
    it. A TypeError raised by the body, or by anything the body calls, always
    holds one: the frame the raise happened in, above the frames of the calls
    that led to it. The frames a decorator adds do not matter, because the
    frame looked for is the one of the wrapped function, not a depth.

    Args:
        error (TypeError): The error the call raised
        func (callable): The function that was called

    Returns:
        bool: True when the body started, False when the arguments did not fit
    """
    target = func
    seen = set()
    # A decorator may hand back a function that claims another one as its
    # wrapped function; the chain ends where a link is missing or repeats, so a
    # link that points at itself cannot loop
    while id(target) not in seen:
        seen.add(id(target))
        wrapped = getattr(target, '__wrapped__', None)
        if wrapped is None:
            break
        target = wrapped

    code = getattr(target, '__code__', None)
    if code is None:
        # A callable written in C has no frame of its own, so there is nothing
        # of the body to look for: a call that left a callee frame is the
        # closest this can tell
        return error.__traceback__.tb_next is not None

    tb = error.__traceback__
    while tb is not None:
        if tb.tb_frame.f_code is code:
            return True
        tb = tb.tb_next
    return False


class ConfigMigrator:
    """
    Run the config migration chains of a mod over one config database.

    A config carries two versions, and both are run here: the chain of alasio
    goes first, then the chain of the mod, in one transaction. The mod scripts
    are written against a version of alasio, so alasio must have converted the
    rows before a mod script reads them.

    A chain is ``_index/migrate.index.json``, decoded into ``MigrateFileRef`` and
    ``MigrateFuncRef``, and the versions it reaches are declared next to the
    declaration of the mod, ``mod_entry.yaml``: the generation reads both from
    the version files, the runtime scans no folder. An argument of a migration
    function is the storage key ``Task_Group`` of the row it receives, and a
    function mutates that row in place and returns None.

    Both chains are stamped at their target whatever a version did: the versions
    are a sequence, and the code in use is the code of the target, so a version
    that failed or could not load is reported and never run again. A version that
    fails does not stop the versions after it, and the chain of the mod runs
    whatever the chain of alasio could convert: a row a failed script left behind
    is read through the model, which falls back to the default of every value it
    refuses and drops the args it does not declare.

    One run is split around the exclusive transaction it needs:

    1. before the lock, the migration scripts of both chains and the validation
       model of every group they declare are loaded, so nothing but in-memory
       work happens under the lock. A record another session advanced between
       this step and the lock is detected under the lock, and only then are the
       chains loaded again, from the version the lock reads;
    2. the lock is taken with ``BEGIN EXCLUSIVE``, so a reader waits instead of
       reading rows the chain is about to replace;
    3. every row the scripts declare is read in one query and decoded into a
       dict; the versions then run in order, alasio first, and hand the
       same dicts to each other, with no write and no encoding in between;
    4. after the last version, every declared row is validated against its model
       and encoded, and only the rows whose bytes changed are written, in one
       batch. A row is never deleted: an emptied group is stored as the empty
       map;
    5. the record of both versions is stamped at the target of the chains and
       the lock is released. The record names the code of the release, not the
       scripts that ran.

    The executor trusts the index and the version files: the declarations they
    make are validated by the generator, not here. What the runtime still
    guards is the data it reads and writes:

    - a version key that is not a number is dropped, and a duplicate version
      keeps its first entry;
    - a version file that cannot load, and a function the entry does not find,
      are reported and skipped, and the rest of the chain still runs;
    - a row that cannot be decoded as a map is read as an empty dict, so a
      version can still write into it;
    - a value the model refuses falls back to the model default, the way the
      read path and the sweep pass do.

    Attributes:
        mod (ModBase): The mod that owns the config, provides the migration index.
        config_name (str): Config database name.
    """

    def __init__(self, mod, config_name, on_step=None):
        """
        Args:
            mod (ModBase): The mod that owns the config.
            config_name (str): Config database name.
            on_step (callable | None): Called after every version ran, with
                (chain, version, values, models), where chain is the owner of
                the chain, "alasio" or the name of the mod: the two chains are
                numbered on their own, so the version alone does not name the
                script that ran. It runs under the exclusive lock, so it must
                not read a file, the database or the network. Defaults to None,
                the versions run without a caller observing them.
        """
        self.mod = mod
        self.config_name = config_name
        self.on_step = on_step
        self.table = AlasioConfigTable(config_name)
        self.key_table = AlasioKeyTable(config_name)
        self._rows_written = 0
        self._rows_unchanged = 0

    def ensure(self):
        """
        Bring the config as close to the migration chains as it can.

        The instance runs one pass and keeps its counters for the report, so a
        second call on the same instance would count the same rows again: a
        caller that needs to run the chains again creates a new instance.

        A config that is already at both target versions answers without loading
        a version file and writes no log; a config without a record counts as one
        of this mod at version 0 of both chains, so its first pass runs them all.

        The version record is read twice: before the lock, and again under it,
        because another session may have advanced the record in between. The
        versions are loaded once for the state of the preflight, and loaded again
        only when the record changed, so a version that session already ran is
        not run a second time here.

        Nothing about a chain is fatal: a version that cannot run is skipped and
        the versions after it still run, and the record of both chains is stamped
        at their target. A config is therefore migrated once: a version that
        failed is never run again, and the rows it left behind are repaired by the
        reader of the model, the way a row written by an older release is.

        Returns:
            ConfigMigrationResult: Versions run on both chains, rows written and
                the reason a config was left as it is.
        """
        started = time.perf_counter()
        target = self.target_version
        alasio_target = self.alasio_target_version

        try:
            # The state answers the result itself when the chains must not run:
            # a config of another mod, a version ahead of its chain, or one
            # already at both target versions. The key reads of the preflight
            # share one cursor, so a config lookup is one checkout of the pool.
            with self.key_table.cursor() as c:
                state = self._read_state(target, alasio_target, started, _cursor_=c)
        except (sqlite3.Error, OSError) as e:
            error = stringify_event(e)
            logger.warning(f'[ConfigMigration] "{self.config_name}": {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, 0, reason=error)
        if isinstance(state, ConfigMigrationResult):
            return state

        # Everything the lock does not depend on is prepared before it: the
        # scripts that can run and the model of every row they declare. A chain
        # holds exactly the versions after the recorded one, so the run does not
        # filter it again.
        applied = state.applied
        alasio_applied = state.alasio_applied
        alasio_chain, chain, keys, models = self._prepare(applied, alasio_applied, target, alasio_target)

        try:
            with self.table.exclusive_transaction() as c:
                state = self._read_state(target, alasio_target, started, _cursor_=c)
                if isinstance(state, ConfigMigrationResult):
                    return state
                if state.applied != applied or state.alasio_applied != alasio_applied:
                    # Another session advanced the record between the preflight
                    # and the lock: the chains prepared for the older state still
                    # hold the versions that session has already run, so they are
                    # rebuilt from the version the lock reads. This is the only
                    # path that loads a version file or a model under the lock,
                    # and it only runs when the record moved.
                    applied = state.applied
                    alasio_applied = state.alasio_applied
                    alasio_chain, chain, keys, models = self._prepare(
                        applied, alasio_applied, target, alasio_target)

                rows, values = self._read_rows(keys, _cursor_=c)
                ran_alasio = []
                for version, (ref, module) in alasio_chain.items():
                    if self._run_version(f'alasio v{version}', ref, module, values):
                        ran_alasio.append(version)
                    self._observe_step(self.alasio.name, version, values, models)
                # The scripts of the mod are written against the rows alasio
                # produces, so alasio goes first; a version of alasio that failed
                # no longer stops the chain of the mod, because a reader repairs
                # what the failed script did not convert
                ran = []
                for version, (ref, module) in chain.items():
                    if self._run_version(f'{self.mod.name} v{version}', ref, module, values):
                        ran.append(version)
                    self._observe_step(self.mod.name, version, values, models)

                self._write(values, rows, models, _cursor_=c)
                # Both chains are stamped at their target whatever failed: the
                # code of this process is the code of the target, and the versions
                # are a sequence, so a failed version must not be run again by the
                # next pass. The rows it left are what the readers repair.
                self._stamp(target, alasio_target, _cursor_=c)
        except (sqlite3.Error, OSError) as e:
            error = stringify_event(e)
            logger.warning(f'[ConfigMigration] "{self.config_name}": {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied,
                alasio_from_version=alasio_applied, reason=error)

        if alasio_target != alasio_applied:
            logger.info(f'[ConfigMigration] "{self.config_name}" alasio v{alasio_applied} -> v{alasio_target}')
        if target != applied:
            logger.info(f'[ConfigMigration] "{self.config_name}" {self.mod.name} v{applied} -> v{target}')
        return ConfigMigrationResult.create(
            self.config_name, self.mod.name, 'migrated', started, applied, to_version=target,
            versions=ran, alasio_from_version=alasio_applied, alasio_to_version=alasio_target,
            alasio_versions=ran_alasio,
            rows_written=self._rows_written, rows_unchanged=self._rows_unchanged)

    """
    The chain
    """

    @cached_property
    def alasio(self):
        """
        Alasio as a mod of its own, for its chain of config migrations.

        The version files of alasio live next to the code that runs them, in
        ``alasio/config/_migrate``, and its index is generated by the generation
        of alasio.

        Returns:
            ModBase: The entry of alasio
        """
        return ModBase(ModEntry.alasio)

    @cached_property
    def migrate_index_data(self):
        """
        Read migrate.index.json and keep the versions that can be ordered.

        The index is generated from the migration folder, so it is read
        optimistically: a key that is not a version is reported and dropped, and
        the same version named twice keeps its first entry.

        Returns:
            dict[int, MigrateFileRef]: key: version, value: the version file and
                its migration functions
        """
        return self._index(self.mod.migrate_index_data(), self.mod.name)

    @cached_property
    def alasio_migrate_index_data(self):
        """
        Read the migration index of alasio, the chain every mod runs first.

        A release of alasio that ships no migration has no index, which the
        reader answers as no chain: the mod chain then runs as usual.

        Returns:
            dict[int, MigrateFileRef]: key: version, value: the version file and
                its migration functions, empty when alasio ships no chain
        """
        return self._index(self.alasio.migrate_index_data(), self.alasio.name)

    @staticmethod
    def _index(data, name):
        """
        The versions of a decoded migration index that can be ordered.

        Args:
            data (dict): Decoded migrate.index.json, key: version as a decimal
                string
            name (str): Name of the owner of the index, for the report

        Returns:
            dict[int, MigrateFileRef]: key: version, value: its index entry
        """
        index = {}
        for key, ref in data.items():
            try:
                version = int(key)
            except (TypeError, ValueError):
                version = 0
            if version < 1:
                logger.warning(f'Config migration index of "{name}": invalid version "{key}", skipped')
                continue
            if version in index:
                logger.warning(f'Config migration index of "{name}": duplicate version {version}, skipped')
                continue
            index[version] = ref
        return index

    @cached_property
    def target_version(self):
        """
        Returns:
            int: Highest version of the chain of the mod, 0 without a version file
        """
        return self.mod.config_version

    @cached_property
    def alasio_target_version(self):
        """
        Returns:
            int: Highest version of the chain of alasio, 0 without a version file
        """
        return self.mod.alasio_config_version

    def _prepare(self, applied, alasio_applied, target, alasio_target):
        """
        Load the versions to run, the rows they declare and the models of them.

        Args:
            applied (int): Version of the mod chain the config is at
            alasio_applied (int): Version of the alasio chain the config is at
            target (int): Version the chain of the mod must reach
            alasio_target (int): Version the chain of alasio must reach

        Returns:
            tuple: The chain of alasio, the chain of the mod, the storage keys
                and the model of every key, see chain(), _keys() and _models()
        """
        alasio_chain = self.chain(self.alasio, self.alasio_migrate_index_data, alasio_applied, alasio_target)
        chain = self.chain(self.mod, self.migrate_index_data, applied, target)
        keys = self._keys(alasio_chain, chain)
        models = self._models(keys)
        return alasio_chain, chain, keys, models

    def chain(self, mod, index, applied, target):
        """
        Load the index entries of the versions after `applied`, up to `target`.

        Only the versions that can still run are looked up, so the cost of a
        config that is already far along does not grow with the history it has
        passed. A version the index does not list is reported and left out, and
        so is a version file that cannot load: the rest of the chain still runs.

        Args:
            mod (ModBase): The mod the chain belongs to, it loads the files
            index (dict[int, MigrateFileRef]): Decoded migrate.index.json
            applied (int): Version the config is already at
            target (int): Version the chain must reach

        Returns:
            dict[int, tuple[MigrateFileRef, ModuleType]]: key: version, value:
                the index entry and the loaded version file
        """
        chain = {}
        for version in range(applied + 1, target + 1):
            ref = index.get(version)
            if ref is None:
                logger.warning(f'Config migration v{version} of "{mod.name}" is not in the index, skipped')
                continue
            try:
                module = mod.get_migrate_module(ref.file)
            except ImportError as e:
                logger.warning(f'Config migration v{version} ("{ref.file}") cannot load: {stringify_event(e)}')
                continue
            chain[version] = (ref, module)
        return chain

    @staticmethod
    def _keys(*chains):
        """
        The storage keys the loaded scripts declare, in declared order.

        Args:
            chains (dict[int, tuple[MigrateFileRef, ModuleType]]): The loaded chains

        Returns:
            list[tuple[str, str]]: One entry per distinct (task, group)
        """
        keys = {}
        for chain in chains:
            for ref, _module in chain.values():
                for func_ref in ref.func:
                    for pair in func_ref.args.values():
                        keys.setdefault(pair, None)
        return list(keys)

    def _models(self, keys):
        """
        Load the validation model of every row the scripts declare.

        The model of a row is the one the task index declares for its storage
        key, resolved before the lock: loading a model file is I/O, and the
        transaction must only hold in-memory work.

        Args:
            keys (list[tuple[str, str]]): Storage keys the scripts declare

        Returns:
            dict[tuple[str, str], Type[Struct] | None]: The model, None when no
                task declares the key
        """
        index = self.mod.task_index_data()
        models = {}
        for task, group in keys:
            try:
                ref = index[task].group[group]
            except KeyError:
                models[(task, group)] = None
                continue
            models[(task, group)] = self.mod.get_group_model(file=ref.file, cls=ref.cls)
        return models

    """
    The rows
    """

    def _read_rows(self, keys, _cursor_):
        """
        Read every declared row and decode it into a dict.

        The table reads a long list of keys in chunks, so a chain that declares
        more keys than one SQL statement can bind stays readable on older SQLite
        runtimes. Every chunk shares the cursor of the transaction, so the rows
        still come from one snapshot.

        A row that does not exist is an empty dict, which lets a version create
        a group. A stored value that is not a map is reported and also read as
        an empty dict: the version may write into it, and the result replaces
        the value no reader could use.

        Args:
            keys (list[tuple[str, str]]): Storage keys the scripts declare
            _cursor_: Cursor of the migration transaction

        Returns:
            tuple[dict[tuple[str, str], ConfigRow], dict[tuple[str, str], dict]]:
                rows: the stored row of every key that has one
                values: the decoded dict of every key
        """
        rows = {}
        if keys:
            events = [_KeyRef(task=task, group=group) for task, group in keys]
            for row in self.table.read_rows(events, _cursor_=_cursor_):
                rows[(row.task, row.group)] = row

        values = {}
        for key in keys:
            row = rows.get(key)
            if row is None or row.value == b'\x80':
                values[key] = {}
                continue
            try:
                value = msgpack_decode(row.value)
            except (msgspec.DecodeError, TypeError, UnicodeDecodeError) as e:
                error = stringify_event(e)
                logger.warning(f'{key[0]}.{key[1]} is stored as an unreadable value, read as an empty row: {error}')
                values[key] = {}
                continue
            if not isinstance(value, dict):
                logger.warning(f'{key[0]}.{key[1]} holds {type(value).__name__}, not a map, read as an empty row')
                values[key] = {}
                continue
            values[key] = value
        return rows, values

    def _write(self, values, rows, models, _cursor_):
        """
        Encode the rows the chain produced and write the changed ones.

        A row is never deleted. An empty group is stored as the empty map, the
        form every reader treats as "every arg at its default":

        - a row that did not exist is created only when it holds a setting, an
          empty map is what a missing row already reads as, so it is not
          written;
        - a row that existed is written with either, a setting or the empty map
          left by a migration that cleared the group.

        Every declared row is validated against its model and encoded the way
        the model writes it, so a row an earlier runtime stored differently is
        normalized once, by the migration. Only the rows whose bytes differ from
        the stored bytes are written, in one batch.

        The rows a failed version declares are part of it: the record is stamped
        at the target, so the failed version is never run again, and the form
        written here is the form the model of this release reads.

        Args:
            values (dict[tuple[str, str], dict]): The rows after the chain
            rows (dict[tuple[str, str], ConfigRow]): The stored rows
            models (dict[tuple[str, str], Type[Struct] | None]): Validation
                model of every row
            _cursor_: Cursor of the migration transaction
        """
        upserts = []
        for key, value in values.items():
            row = rows.get(key)
            # A missing row is read as the empty map, so it is compared with the
            # same bytes a stored empty row holds
            old_bytes = row.value if row is not None else b'\x80'
            if value:
                payload = self._encode(key, value, models.get(key))
                if payload is None:
                    continue
            else:
                # An empty group needs no validation: the empty map is what the
                # model answers for it, and it is the smaller form of the row
                payload = b'\x80'
            if payload == old_bytes:
                self._rows_unchanged += 1
                continue
            upserts.append(ConfigRow(task=key[0], group=key[1], value=payload))

        if upserts:
            self.table.upsert_row(upserts, conflicts=('task', 'group'), updates='value', _cursor_=_cursor_)
            self._rows_written = len(upserts)

    def _encode(self, key, value, model):
        """
        Validate a row against its model and encode the row the model writes.

        The row is converted once, so the payload written is the encoding of the
        object the model answered: an arg the model does not declare is dropped,
        a value it rejects is replaced by the model default, and the bytes are
        the ones a writer of this model produces.

        Args:
            key (tuple[str, str]): Storage key of the row
            value (dict): The row after the chain
            model (Type[Struct] | None): Validation model of the row

        Returns:
            bytes | None: The payload to store, None when the row cannot be
                written and is left as it is
        """
        task, group = key
        if model is None:
            # No task declares the key, so there is no model to validate it
            # against: the row is stored the way the migration wrote it
            logger.warning(f'{task}.{group} has no model, the row is stored the way the migration wrote it')
            try:
                return msgpack_encode(value)
            except (msgspec.EncodeError, TypeError) as e:
                logger.warning(f'{task}.{group} cannot be encoded, it is left as it is: {stringify_event(e)}')
                return None

        # The repair is applied to the dict in place, which is the row of this
        # run: it is not read again after the write
        obj, errors = convert_with_default(value, model)
        if obj is NODEFAULT:
            logger.warning(f'{task}.{group} cannot be validated: the model has no default for a required field')
            return None
        for error in errors:
            # A value the current model rejects falls back to the model default,
            # the way the read path and the sweep pass do
            logger.warning(f'Config data inconsistent at "{self.config_name}" {task}.{group}: {error.msg}')
        try:
            return msgpack_encode(obj)
        except (msgspec.EncodeError, TypeError) as e:
            logger.warning(f'{task}.{group} cannot be encoded, it is left as it is: {stringify_event(e)}')
            return None

    """
    One version
    """

    def _observe_step(self, chain, version, values, models):
        """
        Hand the rows of one version to the observer, if a caller asked for one.

        The observer runs inside the transaction and after both a version that
        ran and one that failed: a failed function may have changed a row
        before it raised, and that row is what the next version receives.

        The chain is named with the version because the two chains are numbered
        on their own: the first version of alasio and the first version of the
        mod both run as v1, and the observer cannot tell them apart otherwise.

        Args:
            chain (str): Owner of the chain, "alasio" or the name of the mod
            version (int): Version that just ran
            values (dict[tuple[str, str], dict]): The rows of the chain
            models (dict[tuple[str, str], Type[Struct] | None]): Validation
                model of every declared row
        """
        if self.on_step is not None:
            self.on_step(chain, version, values, models)

    def _run_version(self, label, ref, module, values):
        """
        Run the migration functions an entry names, in index order.

        The functions receive the dicts read under the lock: a function mutates
        the dict in place, and the next version reads the same dict, so no
        version writes or encodes anything.

        Every function reports the args it changed, so the log of a version is
        the lines of its effects; a version that changed nothing writes none.

        A function the file does not define, a function whose arguments do not
        match the entry (``TypeError``), a function that raises and a function
        that returns a value are all reported and skipped: the remaining
        functions and versions still run.

        Args:
            label (str): Version being run, as the log names it, e.g.
                "example_mod v2" or "alasio v2"
            ref (MigrateFileRef): Entry of the version in migrate.index.json
            module: The loaded version file
            values (dict[tuple[str, str], dict]): The rows of the chain

        Returns:
            bool: True when every function of the version ran
        """
        ok = True
        for func_ref in ref.func:
            if not self._run_function(label, ref, func_ref, module, values):
                ok = False
        if not ok:
            logger.warning(f'[ConfigMigration] "{self.config_name}" {label}: failed')
        return ok

    def _run_function(self, label, ref, func_ref, module, values):
        """
        Run one migration function and log what it changed in its rows.

        The row of an argument is the same dict the chain hands on, so the
        function is given it directly. The rows are copied once before the call,
        which is what the patch log compares against: a row is small plain data,
        and a function may change a nested value, which a shallow copy would
        share with the original and hide from the comparison.

        A function that raised may have changed a row before it did, so its
        changes are reported either way.

        Args:
            label (str): Version being run, as the log names it
            ref (MigrateFileRef): Entry of the version in migrate.index.json
            func_ref (MigrateFuncRef): The function to run
            module: The loaded version file
            values (dict[tuple[str, str], dict]): The rows of the chain

        Returns:
            bool: True when the function ran
        """
        try:
            func = getattr(module, func_ref.name)
        except AttributeError:
            logger.warning(f'{ref.file}: no function "{func_ref.name}", the entry is skipped')
            return False

        kwargs = {
            name: values[pair]
            for name, pair in func_ref.args.items()
        }
        before = {name: deepcopy(row) for name, row in kwargs.items()}

        try:
            result = func(**kwargs)
        except TypeError as e:
            ok = False
            try:
                started = body_started(e, func)
            except Exception as trace_error:
                # body_started() reads the frames of a callable the mod wrote.
                # One whose frames cannot be read must not fail the migration,
                # so the error is reported as the error of the call itself
                logger.warning(f'{ref.file}: {func_ref.name}() cannot be traced, {stringify_event(trace_error)}')
                started = True
            if started:
                logger.warning(f'{ref.file}: {func_ref.name}() raised: {stringify_event(e)}')
            else:
                logger.warning(f'{ref.file}: {func_ref.name}() was not run, {stringify_event(e)}')
        except Exception as e:
            ok = False
            logger.warning(f'{ref.file}: {func_ref.name}() raised: {stringify_event(e)}')
        else:
            ok = True
            if result is not None:
                logger.warning(f'{ref.file}: {func_ref.name}() returned {type(result).__name__}, the value is ignored')
                close = getattr(result, 'close', None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass

        self._log_changes(label, func_ref, before, kwargs)
        return ok

    def _log_changes(self, label, func_ref, before, after):
        """
        Log what a function changed in the rows it received.

        The events come from ``deep_iter_patch()``, the shape of a json patch: a
        function that added an arg reports ``add``, one that replaced an arg
        reports ``set``, one that removed an arg reports ``del``. Each arg is one
        line, so a change is found by its path in the log.

        The events of one function are sorted by the storage key of the row and
        the path in it: the patch walk visits the keys of one level in the order
        of a set, which differs between processes.

        Args:
            label (str): Version being run, as the log names it
            func_ref (MigrateFuncRef): The function that ran
            before (dict[str, dict]): key: argument name, value: the row before
                the call
            after (dict[str, dict]): key: argument name, value: the row after
                the call
        """
        events = [
            ('.'.join((task, group) + tuple(map(str, path))), op, value)
            for name, (task, group) in func_ref.args.items()
            for op, path, value in deep_iter_patch(before[name], after[name])
        ]
        events.sort(key=lambda event: event[0])
        for key, op, value in events:
            if op == OP_DEL:
                logger.info(f'[ConfigMigration] "{self.config_name}" {label} {func_ref.name}: del {key}')
            else:
                logger.info(
                    f'[ConfigMigration] "{self.config_name}" {label} {func_ref.name}: {op} {key}={value!r}')

    """
    The state
    """

    def _stamp(self, version, alasio_version, _cursor_):
        """
        Write the record of both versions.

        Both versions are written together, so a config never names one chain
        and leaves the other at the value of a record that no longer matches
        the rows.

        Args:
            version (int): Mod version to record
            alasio_version (int): Alasio version to record
            _cursor_: Cursor of the migration transaction
        """
        self.key_table.config_version_set(
            ConfigVersion(mod=self.mod.name, version=version, alasio_version=alasio_version),
            _cursor_=_cursor_,
        )

    def _read_state(self, target, alasio_target, started, _cursor_=None):
        """
        Read the version record and decide whether the chains run.

        A config without a version record is taken as one of the mod it names,
        at version 0 of both chains: the record is written by the chain that
        first reaches a version, so a config created before the versions were
        recorded joins the chains without a migration of its own, and the Mod
        key it carries still decides whose config it is. A config that names no
        mod either is taken as one of this mod, which is what a config of the
        very mod being migrated answers. A record written before alasio had a
        chain of its own names no alasio version, which is version 0.

        Args:
            target (int): Version of the chain of the mod
            alasio_target (int): Version of the chain of alasio
            started (float): Start of the call, for the result of a config that
                is left as it is
            _cursor_: Cursor of a transaction to join, None for a plain read

        Returns:
            _State | ConfigMigrationResult: The state to migrate, or the result
                of a config that is left as it is: another mod, a version ahead
                of its chain, or a config already at both target versions.
        """
        record = self.key_table.config_version_get(_cursor_=_cursor_)
        key_mod = self.key_table.mod_get(_cursor_=_cursor_)
        if record is None:
            record = ConfigVersion(mod=key_mod or self.mod.name)

        applied = record.version
        alasio_applied = record.alasio_version
        owner = record.mod
        error = ''
        if key_mod and owner and key_mod != owner:
            error = f'it records mod "{key_mod}" and version record mod "{owner}"'
        elif key_mod and key_mod != self.mod.name:
            error = f'it belongs to mod "{key_mod}"'
        elif owner and owner != self.mod.name:
            error = f'its version record belongs to mod "{owner}"'

        if error:
            logger.warning(f'[ConfigMigration] "{self.config_name}" is left as it is: {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied,
                alasio_from_version=alasio_applied, reason=error)
        if applied > target:
            error = f'it is at version {applied}, ahead of the chain of "{self.mod.name}" at version {target}'
            logger.warning(f'[ConfigMigration] "{self.config_name}" is left as it is: {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied,
                alasio_from_version=alasio_applied, reason=error)
        if alasio_applied > alasio_target:
            error = (f'it is at alasio version {alasio_applied}, ahead of the chain of alasio '
                     f'at version {alasio_target}')
            logger.warning(f'[ConfigMigration] "{self.config_name}" is left as it is: {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied,
                alasio_from_version=alasio_applied, reason=error)
        if applied == target and alasio_applied == alasio_target:
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'up_to_date', started, applied,
                alasio_from_version=alasio_applied)
        return _State(applied=applied, alasio_applied=alasio_applied)


def migrate_config(mod, config_name):
    """
    Run the migration chains of one config and contain every failure.

    The chains are maintenance: a version that cannot run is reported, the
    versions after it still run, and both chains are stamped at their target, so
    a failed version is never retried and a caller never has to decide what a
    failed migration means for the config it is about to read or serve. A config
    of another mod is reported by ``ConfigMigrator.ensure()`` itself and skipped.

    Args:
        mod (ModBase): The mod that owns the config
        config_name (str): Config database name

    Returns:
        ConfigMigrationResult | None: The result of the pass, None when the pass
            raised instead of answering (already logged)
    """
    try:
        return ConfigMigrator(mod, config_name).ensure()
    except Exception as e:
        # ensure() reports the failures it expects (a version file that does
        # not load, a database error); anything else is a bug of a version file
        # or of this build. The config keeps working either way
        logger.warning(f'[ConfigMigration] "{config_name}": {stringify_event(e)}')
        logger.exception(e)
        return None
