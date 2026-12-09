import sqlite3
import time
from copy import deepcopy

import msgspec
from msgspec import NODEFAULT
from msgspec.msgpack import decode as msgpack_decode, encode as msgpack_encode
from msgspecerror import convert_with_default

from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.config.update.model import ConfigMigrationResult
from alasio.ext.cache import cached_property
from alasio.ext.deep import OP_DEL, deep_iter_patch
from alasio.ext.file.loadpy import loadpy
from alasio.ext.path.calc import joinnormpath
from alasio.logger import logger
from alasio.logger.utils import stringify_event


class _State:
    """
    What the key table says about a config that still has versions to run.

    Attributes:
        applied (int): Version the user data is at, 0 without a record
        record (ConfigVersion | None): The version record, None without one
    """
    __slots__ = ('applied', 'record')

    def __init__(self, applied, record):
        self.applied = applied
        self.record = record


class _KeyRef(msgspec.Struct):
    """
    The storage key of a row, in the shape AlasioConfigTable.read_rows() takes.
    """
    task: str
    group: str


class ConfigMigrator:
    """
    Run the config update chain of a mod over one config database.

    The chain is ``_index/update.index.json``, decoded into ``UpdateFileRef``
    and ``UpdateFuncRef``. An argument of an update function is the storage key
    ``Task_Group`` of the row it receives, and a function mutates that row in
    place and returns None.

    One run is split around the exclusive transaction it needs:

    1. before the lock, the update scripts and the validation model of every
       group the scripts declare are loaded, so nothing but in-memory work
       happens under the lock;
    2. the lock is taken with ``BEGIN EXCLUSIVE``, so a reader waits instead of
       reading rows the chain is about to replace;
    3. every row the scripts declare is read in one query and decoded into a
       dict; the versions then run in order and hand the same dicts to each
       other, with no write and no encoding in between;
    4. after the last version, every declared row is validated against its model
       and encoded, and only the rows whose bytes changed are written, in one
       batch. A row is never deleted: an emptied group is stored as the empty
       map;
    5. the version record is stamped and the lock is released.

    The executor trusts the index and the update files: the declarations they
    make are validated by the generator, not here. What the runtime still
    guards is the data it reads and writes:

    - a version key that is not a number is dropped, and a duplicate version
      keeps its first entry;
    - a version file that cannot load, and a function the entry does not find,
      are reported and skipped, and the rest of the chain still runs;
    - a row that cannot be decoded as a map is read as an empty dict, so a
      version can still write into it;
    - a value the model refuses falls back to the model default, the way the
      read path and the repair pass do.

    Attributes:
        mod (ModBase): The mod that owns the config, provides the update index.
        config_name (str): Config database name.
    """

    def __init__(self, mod, config_name):
        """
        Args:
            mod (ModBase): The mod that owns the config.
            config_name (str): Config database name.
        """
        self.mod = mod
        self.config_name = config_name
        self.table = AlasioConfigTable(config_name)
        self.key_table = AlasioKeyTable(config_name)
        self._rows_written = 0
        self._rows_unchanged = 0

    def ensure(self):
        """
        Bring the config as close to the update chain as it can.

        The instance runs one chain and keeps its counters for the report, so a
        second call on the same instance would count the same rows again: a
        caller that needs to run the chain again creates a new instance.

        A config that is already at the target version answers without loading a
        version file and writes no log; a config without a record is at version
        0, so its first pass runs the whole chain.

        Nothing about the chain is fatal: a version that cannot run is skipped,
        and the config is stamped at the highest version that did run.

        Returns:
            ConfigMigrationResult: Versions run, rows written and the reason a
                config was left as it is.
        """
        started = time.perf_counter()
        target = self.target_version

        try:
            # The state answers the result itself when the chain must not run:
            # a config of another mod, a version ahead of the chain, or one
            # already at the target version. The key reads of the preflight share
            # one cursor, so a config lookup is one checkout of the pool.
            with self.key_table.cursor() as c:
                state = self._read_state(target, started, _cursor_=c)
        except (sqlite3.Error, OSError) as e:
            error = stringify_event(e)
            logger.warning(f'[ConfigMigration] "{self.config_name}": {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, 0, reason=error)
        if isinstance(state, ConfigMigrationResult):
            return state

        # Everything the lock does not depend on is prepared before it: the
        # scripts that can run and the model of every row they declare. The
        # chain holds exactly the versions after the recorded one, so the run
        # does not filter it again.
        applied = state.applied
        chain = self.chain(applied)
        keys = self._keys(chain)
        models = self._models(keys)

        try:
            with self.table.exclusive_transaction() as c:
                state = self._read_state(target, started, _cursor_=c)
                if isinstance(state, ConfigMigrationResult):
                    return state
                applied = state.applied

                rows, values = self._read_rows(keys, _cursor_=c)
                ran = []
                for version, (ref, module) in chain.items():
                    if self._run_version(version, ref, module, values):
                        ran.append(version)

                if not ran:
                    reason = 'no update file could run'
                    logger.warning(f'[ConfigMigration] "{self.config_name}" is left at version {applied}: {reason}')
                    return ConfigMigrationResult.create(
                        self.config_name, self.mod.name, 'skipped', started, applied, reason=reason)

                self._write(values, rows, models, _cursor_=c)
                stamped = max(ran)
                self._stamp(state.record, stamped, _cursor_=c)
        except (sqlite3.Error, OSError) as e:
            error = stringify_event(e)
            logger.warning(f'[ConfigMigration] "{self.config_name}": {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied, reason=error)

        logger.info(f'[ConfigMigration] "{self.config_name}" {applied} -> {stamped}')
        return ConfigMigrationResult.create(
            self.config_name, self.mod.name, 'migrated', started, applied, to_version=stamped, versions=ran,
            rows_written=self._rows_written, rows_unchanged=self._rows_unchanged)

    """
    The chain
    """

    @cached_property
    def update_index_data(self):
        """
        Read update.index.json and keep the versions that can be ordered.

        The index is generated from the update folder, so it is read
        optimistically: a key that is not a version is reported and dropped, and
        the same version named twice keeps its first entry.

        Returns:
            dict[int, UpdateFileRef]: key: version, value: the version file and
                its update functions
        """
        index = {}
        for key, ref in self.mod.update_index_data().items():
            try:
                version = int(key)
            except (TypeError, ValueError):
                version = 0
            if version < 1:
                logger.warning(f'Config update index of "{self.mod.name}": invalid version "{key}", skipped')
                continue
            if version in index:
                logger.warning(f'Config update index of "{self.mod.name}": duplicate version {version}, skipped')
                continue
            index[version] = ref
        return index

    @cached_property
    def target_version(self):
        """
        Returns:
            int: Highest version of the chain, 0 when the mod has no version file
        """
        return max(self.update_index_data, default=0)

    def chain(self, applied):
        """
        Load the index entries of the versions after `applied`.

        Only the versions that can still run are looked up, so the cost of a
        config that is already far along does not grow with the history it has
        passed. A version the index does not list is reported and left out, and
        so is a version file that cannot load: the rest of the chain still runs.

        Args:
            applied (int): Version the config is already at

        Returns:
            dict[int, tuple[UpdateFileRef, ModuleType]]: key: version, value:
                the index entry and the loaded version file
        """
        chain = {}
        for version in range(applied + 1, self.target_version + 1):
            ref = self.update_index_data.get(version)
            if ref is None:
                logger.warning(f'Config update v{version} of "{self.mod.name}" is not in the index, skipped')
                continue
            try:
                module = loadpy(joinnormpath(self.mod.path_config, ref.file))
            except ImportError as e:
                logger.warning(f'Config update v{version} ("{ref.file}") cannot load: {stringify_event(e)}')
                continue
            chain[version] = (ref, module)
        return chain

    @staticmethod
    def _keys(chain):
        """
        The storage keys the loaded scripts declare, in declared order.

        Args:
            chain (dict[int, tuple[UpdateFileRef, ModuleType]]): The loaded chain

        Returns:
            list[tuple[str, str]]: One entry per distinct (task, group)
        """
        keys = {}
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
        Read every declared row in one query and decode it into a dict.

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
          left by an update that cleared the group.

        Every declared row is validated against its model and encoded the way
        the model writes it, so a row an earlier runtime stored differently is
        normalized once, by the migration. Only the rows whose bytes differ from
        the stored bytes are written, in one batch.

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
            # against: the row is stored the way the update wrote it
            logger.warning(f'{task}.{group} has no model, the row is stored the way the update wrote it')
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
            # the way the read path and the repair pass do
            logger.warning(f'Config data inconsistent at "{self.config_name}" {task}.{group}: {error.msg}')
        try:
            return msgpack_encode(obj)
        except (msgspec.EncodeError, TypeError) as e:
            logger.warning(f'{task}.{group} cannot be encoded, it is left as it is: {stringify_event(e)}')
            return None

    """
    One version
    """

    def _run_version(self, version, ref, module, values):
        """
        Run the update functions an entry names, in index order.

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
            version (int): Version being run
            ref (UpdateFileRef): Entry of the version in update.index.json
            module: The loaded version file
            values (dict[tuple[str, str], dict]): The rows of the chain

        Returns:
            bool: True when every function of the version ran
        """
        ok = True
        for func_ref in ref.func:
            if not self._run_function(version, ref, func_ref, module, values):
                ok = False
        if not ok:
            logger.warning(f'[ConfigMigration] "{self.config_name}" v{version}: failed')
        return ok

    def _run_function(self, version, ref, func_ref, module, values):
        """
        Run one update function and log what it changed in its rows.

        The row of an argument is the same dict the chain hands on, so the
        function is given it directly. The rows are copied once before the call,
        which is what the patch log compares against: a row is small plain data,
        and a function may change a nested value, which a shallow copy would
        share with the original and hide from the comparison.

        A function that raised may have changed a row before it did, so its
        changes are reported either way.

        Args:
            version (int): Version being run
            ref (UpdateFileRef): Entry of the version in update.index.json
            func_ref (UpdateFuncRef): The function to run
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

        self._log_changes(version, func_ref, before, kwargs)
        return ok

    def _log_changes(self, version, func_ref, before, after):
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
            version (int): Version being run
            func_ref (UpdateFuncRef): The function that ran
            before (dict[str, dict]): key: argument name, value: the row before
                the call
            after (dict[str, dict]): key: argument name, value: the row after
                the call
        """
        events = [
            ('.'.join((task, group) + tuple(map(str, path))), op, value)
            for name, row in after.items()
            for task, group in (func_ref.args[name],)
            for op, path, value in deep_iter_patch(before[name], row)
        ]
        events.sort(key=lambda event: event[0])
        for key, op, value in events:
            if op == OP_DEL:
                logger.info(f'[ConfigMigration] "{self.config_name}" v{version} {func_ref.name}: del {key}')
            else:
                logger.info(
                    f'[ConfigMigration] "{self.config_name}" v{version} {func_ref.name}: {op} {key}={value!r}')

    """
    The state
    """

    def _stamp(self, record, version, _cursor_):
        """
        Write the version record, preserving the library version.

        The mod version and the library version advance together, so this
        executor writes the record with the library version it found. The
        library chain is a separate executor that advances the other field.

        Args:
            record (ConfigVersion | None): Record read inside the transaction
            version (int): Mod version to record
            _cursor_: Cursor of the migration transaction
        """
        self.key_table.config_version_set(
            ConfigVersion(
                mod=self.mod.name,
                version=version,
                alasio_version=record.alasio_version if record is not None else 0,
            ),
            _cursor_=_cursor_,
        )

    def _read_state(self, target, started, _cursor_=None):
        """
        Read the version record and decide whether the chain runs.

        A config without a version record is at version 0: the record is
        written by the chain that first reaches a version, so the absence of
        the record is the whole answer.

        Args:
            target (int): Version of the chain
            started (float): Start of the call, for the result of a config that
                is left as it is
            _cursor_: Cursor of a transaction to join, None for a plain read

        Returns:
            _State | ConfigMigrationResult: The state to migrate, or the result
                of a config that is left as it is: another mod, a version ahead
                of the chain, or a config already at the target version.
        """
        record = self.key_table.config_version_get(_cursor_=_cursor_)
        key_mod = self._read_mod(_cursor_=_cursor_)
        applied = record.version if record is not None else 0

        record_mod = record.mod if record is not None else ''
        error = ''
        if key_mod and record_mod and key_mod != record_mod:
            error = f'it records mod "{key_mod}" and version record mod "{record_mod}"'
        elif key_mod and key_mod != self.mod.name:
            error = f'it belongs to mod "{key_mod}"'
        elif record_mod and record_mod != self.mod.name:
            error = f'its version record belongs to mod "{record_mod}"'

        if error:
            logger.warning(f'[ConfigMigration] "{self.config_name}" is left as it is: {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied, reason=error)
        if applied > target:
            error = f'it is at version {applied}, ahead of the chain of "{self.mod.name}" at version {target}'
            logger.warning(f'[ConfigMigration] "{self.config_name}" is left as it is: {error}')
            return ConfigMigrationResult.create(
                self.config_name, self.mod.name, 'skipped', started, applied, reason=error)
        if applied == target:
            return ConfigMigrationResult.create(self.config_name, self.mod.name, 'up_to_date', started, applied)
        return _State(applied=applied, record=record)

    def _read_mod(self, _cursor_=None):
        """
        Read the mod name recorded in the key table with the caller's cursor.

        ``AlasioKeyTable.mod_get()`` reads through a cursor of its own, which
        would not join the migration transaction: on an in-memory config it
        would even read another database. The value is decoded here from the
        transaction, with the same tolerance for a broken file as ``mod_get()``.

        Args:
            _cursor_: Cursor of a transaction to join, None for a plain read

        Returns:
            str: Mod name, '' when the key is missing or unreadable
        """
        try:
            row = self.key_table.select_one(key='Mod', _cursor_=_cursor_)
        except (sqlite3.DatabaseError, msgspec.ValidationError):
            return ''
        if row is None:
            return ''
        try:
            return row.value.decode()
        except (AttributeError, UnicodeDecodeError):
            return ''
