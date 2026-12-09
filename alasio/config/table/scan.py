import os
from collections import deque
from copy import deepcopy
from typing import Union

import msgspec

from alasio.backend.reactive.event import RpcValueError
from alasio.config.table.base import AlasioConfigDB, AlasioGuiDB
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.db.conn import SQLITE_POOL
from alasio.ext import env
from alasio.ext.concurrent.threadpool import THREAD_POOL
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.ext.path.validate import validate_filename
from alasio.logger import logger


class ConfigFile(msgspec.Struct):
    # config name
    name: str
    # mod name
    mod: str

    def read_mod_name(self):
        self.mod = AlasioKeyTable(self.name).mod_get()


def validate_config_name(config_name):
    """
    Args:
        config_name (str):

    Returns:
        str: error message if config name is invalid
            or empty string "" if valid
    """
    try:
        validate_filename(config_name)
    except ValueError as e:
        return str(e)
    # Internal names are not allowed
    # 'gui', 'webapp' are preserved for log files
    # ':memory:' is in-memory sqlite3 database
    name_lower = config_name.lower()
    if name_lower in ('gui', 'webapp', ':memory:'):
        return f'Config name is protected: "{config_name}"'
    # "template*" are config templates for dev purpose
    if name_lower.startswith('template'):
        return f'Config name is protected: "{config_name}"'
    return ''


def iter_local_files():
    """
    Scan all config files, except gui.db

    Yields:
        ConfigFile:
    """
    folder = env.PROJECT_ROOT / 'config'
    for file in folder.iter_files(ext='.db'):
        name = file.stem
        error = validate_config_name(name)
        if error:
            continue
        yield ConfigFile(name=name, mod='')


class DndRequest(msgspec.Struct):
    name: str
    gid: Union[float, int]
    iid: Union[float, int]


class ConfigInfo(msgspec.Struct):
    # config name
    name: str
    # mod name
    mod: str
    # scheduler group ID
    gid: int
    # instance ID in scheduler group
    iid: int
    # extra info in msgpack
    # b'\x80' is {} in msgpack
    extra: bytes = b'\x80'
    id: int = 0


class ConfigExtra(msgspec.Struct):
    # Run this instance once backend startup finished
    startup: bool = False


class ScanTable(AlasioGuiDB):
    TABLE_NAME = 'scan'
    CREATE_TABLE = """
        CREATE TABLE "{TABLE_NAME}" (
        "id" INTEGER NOT NULL,
        "name" TEXT NOT NULL,
        "mod" TEXT NOT NULL,
        "gid" INTEGER NOT NULL,
        "iid" INTEGER NOT NULL,
        "extra" BLOB NOT NULL,
        PRIMARY KEY ("id"),
        UNIQUE ("name"),
        UNIQUE ("gid", "iid")
    );
    """
    MODEL = ConfigInfo

    @staticmethod
    def resort_configs(configs):
        """
        Re-sorts a dictionary of ConfigInfo objects in-place.

        This function sorts the values of the input dictionary based on their current gid/iid
        and then assigns new, clean, 1-based, continuous integer gid/iid values directly to the objects.

        Args:
            configs (dict[str, ConfigInfo]):
                key: config name, value: ConfigInfo object
        """
        sorted_rows = sorted(configs.values(), key=lambda r: (r.gid, r.iid))

        new_gid = 0
        new_iid = 0
        last_gid = float('-inf')

        for row in sorted_rows:
            if row.gid > last_gid:
                # row request itself a new gid
                new_gid += 1
                new_iid = 1
            else:
                # row in the same group, increase iid
                new_iid += 1

            last_gid = row.gid

            # In-place modification
            row.gid = new_gid
            row.iid = new_iid

    def update_with_conflict_resolution(self, old_configs, new_configs, _cursor_):
        """
        Updates the database from an old state to a new state, resolving conflicts.
        old_configs and new_configs should have rows with the same config names.

        Args:
            old_configs (dict[str, ConfigInfo]):
            new_configs (dict[str, ConfigInfo]):
            _cursor_:
        """
        pending_updates = []
        current_positions = {(row.gid, row.iid) for row in old_configs.values()}

        # iter updates
        for name, new_row in new_configs.items():
            try:
                old_row = old_configs[name]
            except KeyError:
                # this shouldn't happen
                continue
            if old_row.gid != new_row.gid or old_row.iid != new_row.iid:
                # logger.info(f"Planning update for '{name}': "
                #             f"old=({old_row.gid}, {old_row.iid}), new=({new_row.gid}, {new_row.iid})")
                pending_updates.append({
                    'row': new_row,
                    'old_pos': (old_row.gid, old_row.iid),
                    'new_pos': (new_row.gid, new_row.iid)
                })

        # If no updates needed, return early
        if not pending_updates:
            return

        # Calculate safe temporary gid base
        # Use max of (max_gid, config_count) + 1 to ensure safety
        max_gid = max((pos[0] for pos in current_positions), default=0)
        temp_gid = max(max_gid, len(old_configs)) + 1

        # Main resolution loop
        no_progress = 0

        while True:
            # Try normal resolution
            while True:
                remaining_updates = []
                for update in pending_updates:
                    target_pos = update['new_pos']

                    # check if target (gid, iid) is available
                    if target_pos not in current_positions:
                        # we are safe
                        row = update['row']
                        old_pos = update['old_pos']

                        row.gid, row.iid = target_pos
                        self.update_row(row, updates=('gid', 'iid'), _cursor_=_cursor_)

                        current_positions.remove(old_pos)
                        current_positions.add(target_pos)
                        logger.info(f'config_dnd: Resolved and updated "{row.name}" from {old_pos} to {target_pos}')
                    else:
                        # target already in use, skip and check in the next pass
                        remaining_updates.append(update)

                if not remaining_updates:
                    # All resolved
                    return
                if len(remaining_updates) < len(pending_updates):
                    # Not all resolved but making progress
                    pending_updates = remaining_updates
                    no_progress = 0
                    continue
                else:
                    # Normal conflict resolution fails, will try to break cycles next
                    pending_updates = remaining_updates
                    no_progress += 1
                    break

            if no_progress >= 2:
                # Oh wait, we just failed after normal-resolve => break-cycle => normal-resolve
                # further trial won't help
                break

            # Try to break cycles
            # Move one conflicting item to temporary position to break potential cycles
            # Pick the first pending update
            update = pending_updates[0]
            row = update['row']
            old_pos = update['old_pos']

            # Move to temporary position
            # Use temp_gid with iid=1, then increment temp_gid for next use
            temp_row = deepcopy(row)
            temp_pos = (temp_gid, 1)
            temp_row.gid = temp_gid
            temp_row.iid = 1
            self.update_row(temp_row, updates=('gid', 'iid'), _cursor_=_cursor_)
            temp_gid += 1

            # Update tracking
            current_positions.remove(old_pos)
            current_positions.add(temp_pos)

            # Update the pending update's old_pos
            update['old_pos'] = temp_pos
            logger.info(f'config_dnd: Moved "{row.name}" to temporary position {temp_pos} to break potential cycle')

        # Failed to make progress even after using temporary position
        def pretty(u):
            config_name = u['row'].name
            return f'"{config_name}" from {u["old_pos"]} to {u["new_pos"]}'

        unresolved = ', '.join([pretty(u) for u in pending_updates])
        error_message = f'config_dnd: Unable to resolve conflicts. Unresolved: {unresolved}'
        logger.error(error_message)
        raise RuntimeError(error_message)

    def select_rows(self, _cursor_=None):
        """
        Returns:
            dict[str, ConfigInfo]:
        """
        rows = self.select(_orderby_=('gid', 'iid'), _cursor_=_cursor_)
        record: "dict[str, ConfigInfo]" = {}
        for row in rows:
            record[row.name] = row
        return record

    def scan(self):
        """
        Scan local files and maintain consistency with gui.db

        Returns:
            dict[str, ConfigInfo]:
        """
        job = THREAD_POOL.start_thread_soon(self.select_rows)

        # local config files
        files = deque()
        with THREAD_POOL.wait_jobs() as pool:
            for row in iter_local_files():
                pool.start_thread_soon(row.read_mod_name)
                files.append(row)
        local: "dict[str, ConfigFile]" = {}
        for row in files:
            if row.mod:
                local[row.name] = row

        # configs in gui.db
        record = job.get()

        with self.cursor(lazy=True) as c:
            # remove not exist
            list_record = list(record)
            for name in list_record:
                if name not in local:
                    # not exist
                    logger.info(f'ConfigScan: Config disappear: "{record[name]}"')
                    self.delete_row(record[name], _cursor_=c)
                    record.pop(name, None)
                    continue
                row = record[name]
                if not row.mod:
                    # empty mod, this shouldn't happen
                    logger.info(f'ConfigScan: Config has empty mod: "{record[name]}"')
                    self.delete_row(record[name], _cursor_=c)
                    record.pop(name, None)
                    continue
                local_row = local[name]
                if row.mod != local_row.mod:
                    # mod changed
                    logger.info(f'ConfigScan: Config "{record[name]}" changed to mod "{local_row.mod}"')
                    row.mod = local_row.mod
                    self.update_row(row, updates='mod', _cursor_=c)
                    continue

            # re-sort gid and iid
            new_record = deepcopy(record)
            self.resort_configs(new_record)
            self.update_with_conflict_resolution(old_configs=record, new_configs=new_record, _cursor_=c)
            record = new_record

            # starts from maximum gid
            gid = 0
            for row in record.values():
                if row.gid > gid:
                    gid = row.gid

            # add new config
            for row in local.values():
                if row.name in record:
                    continue
                gid += 1
                iid = 1
                new = ConfigInfo(name=row.name, mod=row.mod, gid=gid, iid=iid)
                logger.info(f'ConfigScan: Config appear: "{new}"')
                self.insert_row(new, _cursor_=c)
                record[row.name] = new

            # lazy commit
            c.commit()

        return record

    def config_add(self, name, mod):
        """
        Create a new config file.

        A config starts at the versions its mod declares, not at version 0: the
        data of a new config is written by the current model, so the chain of
        migrations must not run over it. The two facts are written together, so
        a config never exists without the record of its versions.

        Args:
            name (str): Config name
            mod (ModBase): The mod the config belongs to, it names the mod and
                the versions the config starts at

        Raises:
            ValueError: If config name is invalid
            FileExistsError: If config file already exists
        """
        error = validate_config_name(name)
        if error:
            raise RpcValueError(error)

        file = AlasioConfigDB.config_file(name)
        if file.exists():
            raise RpcValueError(f'Config file to add already exists {file}')

        # create
        logger.info(
            f'config_add: name="{name}", mod="{mod.name}", version={mod.config_version}, '
            f'alasio_version={mod.alasio_config_version}')
        table = AlasioKeyTable(name)
        with table.immediate_transaction() as c:
            table.mod_set(mod.name, _cursor_=c)
            table.config_version_set(
                ConfigVersion(
                    mod=mod.name,
                    version=mod.config_version,
                    alasio_version=mod.alasio_config_version,
                ),
                _cursor_=c,
            )

    def config_del(self, name):
        """
        Delete a config file.
        If file not exist, consider as success

        Args:
            name (str):

        Raises:
            ValueError: If config name is invalid
        """
        error = validate_config_name(name)
        if error:
            raise RpcValueError(error)

        # delete
        logger.info(f'config_del: name="{name}"')
        file = AlasioConfigDB.config_file(name)
        SQLITE_POOL.delete_file(file)

    def config_rename(self, old_name, new_name):
        """
        Rename a config file

        Args:
            old_name (str):
            new_name (str):
        """
        error = validate_config_name(old_name)
        if error:
            raise RpcValueError(error)
        error = validate_config_name(new_name)
        if error:
            raise RpcValueError(error)

        if old_name == new_name:
            raise RpcValueError(f'new_name is the same as old_name: "{new_name}"')
        old_file = AlasioConfigDB.config_file(old_name)
        new_file = AlasioConfigDB.config_file(new_name)
        if not old_file.exists():
            raise RpcValueError(f'Config file to rename does not exist: {old_file}')

        # On case-insensitive filesystems (Windows), a case-only rename like
        # "alas" -> "Alas" refers to the same file on disk, so new_file.exists()
        # returns True. Use os.path.samefile to distinguish this from a real collision.
        if new_file.exists():
            try:
                is_same = os.path.samefile(old_file, new_file)
            except FileNotFoundError:
                is_same = False
            if not is_same:
                raise RpcValueError(f'Config file with new name already exists: {new_file}')

        # rename (os.rename works for case-only renames on Windows)
        logger.info(f'config_rename: old_name="{old_name}", new_name="{new_name}"')
        try:
            SQLITE_POOL.rename_file(old_file, new_file)
        except FileNotFoundError:
            raise RpcValueError(f'Config file to rename does not exist: {old_file}')
        except FileExistsError:
            raise RpcValueError(f'Config file with new name already exists: {new_file}')

        # update scan table
        with self.cursor() as c:
            row = self.select_one(name=old_name, _cursor_=c)
            if row is not None:
                row.name = new_name
                self.upsert_row(row, updates='name')

    def config_copy(self, source, target):
        """
        Copy an existing config as a new config

        Args:
            source (str):
            target (str):
        """
        error = validate_config_name(source)
        if error:
            raise RpcValueError(error)
        error = validate_config_name(target)
        if error:
            raise RpcValueError(error)

        if source == target:
            raise RpcValueError(f'Target is the same as source: "{target}"')
        source_file = AlasioConfigDB.config_file(source)
        target_file = AlasioConfigDB.config_file(target)
        if target_file.exists():
            raise RpcValueError(f'Target file to copy already exists: {target_file}')

        # copy
        try:
            content = atomic_read_bytes(source_file)
        except FileNotFoundError:
            raise RpcValueError(f'Source file to copy not found: {source_file}') from None
        logger.info(f'config_copy: source="{source}", target="{target}"')
        atomic_write(target_file, content)

    def config_dnd(self, configs):
        """
        Handles drag-and-drop sorting requests from the frontend.

        Let's say we have:
        A: (gid=1, iid=1)
        B: (gid=2, iid=1)
        C: (gid=3, iid=1)
        If you request C: (gid=1.99, iid=1)
            C will be inserted between A and B, and hava a standalone group, gid=2,
            B will be pushed to gid=3
        If you request C: (gid=2, iid=0.99)
            C will be inserted in to B's group (gid=2) and before B, iid=1
            B will be pushed to iid=2
        If you request C: (gid=2, iid=1.99)
            C will be inserted in to B's group (gid=2) and after B, iid=2

        Args:
            configs (list[DndRequest]):
        """
        for config in configs:
            error = validate_config_name(config.name)
            if error:
                raise RpcValueError(error)

        # No lazy cursor, since we select first
        with self.cursor() as c:
            record = self.select_rows(_cursor_=c)
            if not record:
                return
            new_record = deepcopy(record)

            # apply request to temp configs
            for config in configs:
                try:
                    row = new_record[config.name]
                except KeyError:
                    # trying to dnd a non-exist row
                    raise RpcValueError(f'Config name "{config.name}" does not exist, cannot perform DND') from None
                row.gid = config.gid
                row.iid = config.iid

            self.resort_configs(new_record)
            self.update_with_conflict_resolution(old_configs=record, new_configs=new_record, _cursor_=c)
            c.commit()
