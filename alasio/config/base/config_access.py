import threading
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Union

from msgspec import NODEFAULT, Struct
from msgspecerror import get_class_annotation_dict, load_msgpack_with_default

from alasio.backend.worker.bridge import BackendBridge
from alasio.backend.worker.event import ConfigEvent
from alasio.base.servertime import ServerTime
from alasio.config._index.config_generated import AlasioConfigGenerated
from alasio.config.alasio.group_proxy import GroupProxy
from alasio.config.const import DataInconsistent
from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.config.entry.model import ConfigSetEvent
from alasio.config.migrate.runner import migrate_config
from alasio.config.sweep.worker import WorkerSweep
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable
from alasio.db.conn import SQLITE_POOL
from alasio.ext.cache import cached_property
from alasio.ext.deep import deep_iter_depth1, deep_iter_depth2, deep_keys_depth1
from alasio.logger import logger


class BatchSetContext:
    def __init__(self, config: "AlasioConfigBaseAccess"):
        self.config = config

    @property
    def depth(self) -> int:
        return getattr(self.config._local, 'batch_depth', 0)

    @depth.setter
    def depth(self, value: int):
        self.config._local.batch_depth = value

    def __enter__(self):
        self.depth += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        depth = self.depth
        if depth > 0:
            depth -= 1
            self.depth = depth
        # Only save if we are back at the top level and auto_save is enabled
        if depth == 0 and self.config.auto_save:
            self.config.save()


class TemporaryContext:
    def __init__(self, config: "AlasioConfigBaseAccess", **kwargs):
        self.config = config
        self.kwargs = kwargs
        self.prev_config = None
        self.prev_const = None

    def __enter__(self):
        self.prev_config, self.prev_const = self.config.override(**self.kwargs)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # rollback
        with self.config._lock:
            for key, value in deep_iter_depth1(self.prev_const):
                self.config._apply_override_const(key, value)
            for group, arg, value in deep_iter_depth2(self.prev_config):
                self.config._apply_override_config(group, arg, value)


class AlasioConfigBaseAccess(AlasioConfigGenerated):
    """
    Config access and task scheduling.
    """
    # subclasses must override this
    entry: ModEntry

    # __slots__ at TYPE_CHECKING only
    # Fooling IDE to give warnings for code like `config.XXX = 1`
    # No __slots__ at runtime because cached_property requires __dict__ which is incompatible with __slots__
    if TYPE_CHECKING:
        __slots__ = (
            # initialized property
            'config_name',
            'mod',
            'task',
            '_config_cached',
            '_data_version',
            '_dict_row',
            '_dict_group',
            '_modified',
            '_sweep',
            '_override_config',
            '_override_const',
            '_override_prev_config',
            'auto_save',
            '_lock',
            '_local',
            'is_template_config',
            # cached_property
            '_annotations',
            '_annotations_alasio',
            '_mod_mismatch',
            'servertime',
            'bound',
        )

    def __init__(self, config_name, task=''):
        """
        Args:
            config_name (str): config name
            task (str): task name
        """
        # This will read ./config/{config_name}.db
        self.config_name = config_name
        try:
            entry = self.__class__.entry
        except AttributeError:
            raise DataInconsistent(f'{self.__class__.__name__} has no "entry" defined') from None
        self.mod = Mod(entry)
        # Sweep of the stored rows, run in a thread of this process: the values
        # a task reads are the ones a pass would write, so the write-back does
        # not have to finish before the task starts.
        # None until the scheduler asks for the one pass of this process, see
        # request_sweep(): a config nothing sweeps never builds it.
        self._sweep: "Union[WorkerSweep, None]" = None
        # Task to run and bind.
        # Task means the name of the function to run in AzurLaneAutoScript class.
        self.task = task
        # Whether config rows are cached
        self._config_cached = False
        # (id of connection, sqlite data_version of connection)
        self._data_version: "tuple[int, int]" = (0, 0)
        # A snapshot of config table, updated on task start and every init_task() call.
        # Key: (task, group). Value: group data in messagepack
        # We don't update config realtime, otherwise things will get really complex if user modify configs
        # when task is running.
        self._dict_row: "dict[tuple[str, str], bytes]" = {}
        # A cache of validated group object
        # Key: (task, group). Value: validated megspec.Struct object
        self._dict_group: "dict[tuple[str, str], Struct]" = {}
        # Modified configs. Key: (task, group, arg). Value: ConfigSetEvent.
        # All variable modifications will be record here and saved in method `save()`.
        self._modified: "dict[tuple[str, str, str], ConfigSetEvent]" = {}
        # Memory-only overrides. Key: Group.Arg. Value: value
        # These override DB values but are not saved to DB.
        self._override_config: "dict[str, dict[str, Any]]" = defaultdict(dict)
        # Const overrides, consts are in uppercase like "USE_DATA_KEY"
        self._override_const: "dict[str, Any]" = {}
        # Original values before the first override, used to rollback in override_clear()
        self._override_prev_config: "dict[str, dict[str, Any]]" = defaultdict(dict)

        # If write after every variable modification.
        self.auto_save = True
        # Re-entrant lock for thread safety
        self._lock = threading.RLock()
        # Thread-local state for context tracking (batch depth, etc)
        self._local = threading.local()
        self._local.batch_depth = 0
        # Template config is used for dev tools
        self.is_template_config = config_name.startswith("template")
        if self.is_template_config:
            # For dev tools
            # The message is for the user of the backend, a test or a dev tool
            # without a backend does not need it
            from alasio.backend.worker.bridge import BackendBridge
            if BackendBridge().inited:
                logger.info("Using template config, which is read only")
            self.auto_save = False

        self.init_task()

    @cached_property
    def _annotations(self):
        return get_class_annotation_dict(self.__class__)

    @cached_property
    def _annotations_alasio(self):
        from alasio.config._index.config_generated import AlasioConfigGenerated
        return get_class_annotation_dict(AlasioConfigGenerated)

    @cached_property
    def servertime(self) -> ServerTime:
        """
        Server time calculation may depend on user settings, mod needs to override this
        Default to server time at UTC+8
        """
        return ServerTime(8)

    @cached_property
    def bound(self):
        """
        Returns a dict of all bound (group, arg) pairs currently loaded.
        This is the Alasio equivalent of the original ALAS ``config.bound``.

        Returns:
            dict:  Key is (group, arg), value is None.
        """
        result = {}
        with self._lock:
            for (_task, group), obj in self._dict_group.items():
                for arg in obj.__struct_fields__:
                    result[(group, arg)] = None
        return result

    def config_cache(self):
        with self._lock:
            if self.is_template_config:
                return
            if self._config_cached:
                return
            # reduce global pool size to 1, so sqlite connection can be consistent
            SQLITE_POOL.pool_size = 1
            # The key table is the record the whole load trusts: it claims the
            # config for this mod and records whether the rows belong to
            # another one. Read before the rows (and before the migration
            # below writes any), once per load; release() drops the answer with
            # the rest of the cache
            mismatch = self._mod_mismatch
            # The stored data follows the files this process serves: the backend
            # runs the same pass at its startup, a worker that starts between
            # the update and the restart serving it brings the rows itself. The
            # chains are idempotent (a converged config answers with a few key
            # reads), and the pass never raises: a failure is logged and the
            # rows are read as they are. It runs under this lock with the pool
            # already reduced, so the snapshot below reads what it wrote
            if not mismatch:
                migrate_config(self.mod, self.config_name)
            # cache config rows
            table = AlasioConfigTable(self.config_name)
            with table.cursor() as c:
                data_version = table.get_data_version(_cursor_=c)
                self._data_version = (id(c.connection), data_version)
                rows: "list[ConfigRow]" = table.select(_cursor_=c)

            dict_row = {}
            for row in rows:
                key = (row.task, row.group)
                dict_row[key] = row.value
            self._dict_row = dict_row
            self._dict_group = {}
            # finish
            self._config_cached = True

    def release(self):
        with self._lock:
            # clear existing cache
            # Note: self._overrides is persisted across init_task
            for key in self._annotations:
                if key in self.__dict__:
                    self.__dict__.pop(key, None)
            self._dict_row.clear()
            self._dict_group.clear()
            self._config_cached = False

            if self._modified:
                # typical unsafe usage is:
                # with config.batch_set():
                #     config.release()
                #     # or config.task_switched()
                #     # or config.check_task_switched()
                logger.error('Trying to release config cache but having unsaved config modifications, '
                             'this could lead to data inconsistency')
            self._modified.clear()
            # clear thread-local state
            depth = getattr(self._local, 'batch_depth', 0)
            if depth > 0:
                logger.error('Trying to release config cache but batch_depth > 0, '
                             'this could lead to data inconsistency')
            self._local.batch_depth = 0

            cached_property.pop(self, 'bound')
            cached_property.pop(self, 'servertime')
            cached_property.pop(self, '_mod_mismatch')

    @cached_property
    def _mod_mismatch(self):
        """
        Whether this config records another mod than the one it is loaded with.

        A config of another mod is not swept: the models of this mod would
        write rows that mod wrote, so the read path keeps its fallback value and
        no pass rewrites or deletes them. A config without a recorded mod is
        claimed for this mod instead, which is the side effect of the read path
        that gives an externally created file its owner.

        Returns:
            bool: True when the config records another mod.
        """
        table = AlasioKeyTable(self.config_name)
        mod_name = table.mod_get()
        # new config
        if not mod_name:
            logger.info(f'Init config="{self.config_name}" as mod="{self.mod.name}"')
            table.mod_set(self.mod.name)
            return False
        # wrong mod
        if mod_name != self.mod.name:
            logger.warning(f'Loading config="{self.config_name}" mod="{mod_name}" as mod="{self.mod.name}", '
                           f'maybe wrong config? Config data sweep is skipped for it.')
            return True
        return False

    def init_task(self, task=None):
        """
        Load the config of the current task

        Binding only reads: it never sweeps. The worker scheduler asks for the
        sweep of the stored rows explicitly, see request_sweep(), so a config
        constructed directly by a test or a dev tool does not write.

        Args:
            task (str): Task to bind, None to keep the task of the config
        """
        with self._lock:
            if task is not None and task != self.task:
                self.task = task
                # The cached groups belong to the previous task
                self.release()

            if self.is_template_config:
                return

            self.config_cache()

            dict_row = self._dict_row
            dict_group = self._dict_group
            for group, group_ref in self.mod.iter_task_groups(self.task):
                key = (group_ref.task, group)
                obj = dict_group.get(key, None)
                if obj is not None:
                    # Groups pre-cached by cross_get() or get_task_schedule() still need a proxy
                    existing = self.__dict__.get(group, None)
                    if (
                        type(existing) is GroupProxy
                        and existing._obj is obj
                        and existing._task == group_ref.task
                        and existing._group == group
                    ):
                        continue
                    setattr(self, group, GroupProxy(_obj=obj, _config=self, _task=group_ref.task, _group=group))
                    continue

                model = self.mod.get_group_model(file=group_ref.file, cls=group_ref.cls)
                if model is None:
                    # DataInconsistent error, ignore to reduce runtime crash
                    continue
                # using dict.get() as user config is more likely to be the same as default
                # b'\x80' is {} in messagepack
                value = dict_row.get(key, b'\x80')
                obj, errors = load_msgpack_with_default(value, model)
                # for error in errors:
                #     logger.warning(f'Config data inconsistent at {row.task}.{row.group}: {error}')
                if obj is NODEFAULT:
                    logger.warning(f'Class "{group_ref.cls}" in "{group_ref.file}" cannot be default constructed')
                    continue
                dict_group[key] = obj

                # create proxy on groups, so we can catch arg set
                proxy = GroupProxy(_obj=obj, _config=self, _task=group_ref.task, _group=group)
                setattr(self, group, proxy)

            # Apply config overrides
            for key, value in self._override_const.items():
                self._apply_override_const(key, value)
            for group, arg, value in deep_iter_depth2(self._override_config):
                self._apply_override_config(group, arg, value)

            # reset class specific cache
            cached_property.pop(self, 'bound')

    def request_sweep(self):
        """
        Sweep the stored rows of this config beside the task that started

        The worker scheduler calls this at the first task start of the
        process: the task keeps the values it has already read, and the pass
        writes them back in a background thread, so a task start never waits
        for the database. The pass is requested explicitly because a directly
        constructed config, in a test or a dev tool, must not write.

        The pass and the worker that runs it are built on the first call, not
        in the constructor: a config that never asks for a sweep never holds
        one. Later calls do nothing. A template config is read only and never
        sweeps. A config whose key table records another mod is not swept either:
        the models of this mod would write rows that belong to the other one, so
        a wrong config stays as it is until it is loaded with its own mod.
        """
        if self.is_template_config:
            return
        with self._lock:
            if self._mod_mismatch:
                # the check has already warned at load; sweeping would turn
                # a config of another mod into rows this mod would write
                return
            if self._sweep is None:
                self._sweep = WorkerSweep(self.mod, self.config_name)
            # release() clears the snapshot and takes the same lock, so the
            # pass copies a complete table, see WorkerSweep.request()
            self._sweep.request(self._dict_row)

    def _resolve_group_ref(self, task, group):
        """
        Resolve the group reference of a task, including the global_bind fallback

        Args:
            task (str):
            group (str):

        Returns:
            ModelGroupRef | NODEFAULT:
        """
        index = self.mod.task_index_data()
        task_ref = index.get(task, None)
        if task_ref is None:
            logger.warning(f'cross_get failed, no such task: "{task}"')
            return NODEFAULT
        invalid = self.mod.invalid_scheduler_refs
        group_ref = task_ref.group.get(group, None)
        if group_ref is not None:
            if invalid and (task, group) in invalid:
                return NODEFAULT
        else:
            # check global_bind
            global_bind = index.get('_global_bind', None)
            if global_bind is not None:
                group_ref = global_bind.group.get(group, None)
                if group_ref is not None and invalid and ('_global_bind', group) in invalid:
                    return NODEFAULT
        if group_ref is None:
            logger.warning(f'cross_get failed, no such group: "{task}.{group}"')
            return NODEFAULT
        return group_ref

    def _cross_get_group(self, task, group):
        """
        Get config group from other task

        Args:
            task (str):
            group (str):

        Returns:
            Struct | NODEFAULT:
        """
        with self._lock:
            # Resolve the group reference first: global_bind and cross-task refs
            # read and write the row of the task that owns the group.
            group_ref = self._resolve_group_ref(task, group)
            if group_ref is NODEFAULT:
                return NODEFAULT

            if task != group_ref.task:
                # A row under the requesting task is a leftover of the old
                # cross_set key bug; the owner row is authoritative.
                stale = self._dict_row.get((task, group), None)
                if stale is not None and stale != self._dict_row.get((group_ref.task, group), b'\x80'):
                    logger.warning(
                        f'DataInconsistent: group "{task}.{group}" refers to "{group_ref.task}.{group}", '
                        f'using the owner row and ignoring stale row "{task}.{group}"'
                    )

            key = (group_ref.task, group)
            obj = self._dict_group.get(key, None)
            if obj is not None:
                return obj

            model = self.mod.get_group_model(file=group_ref.file, cls=group_ref.cls)
            if model is None:
                # DataInconsistent error, ignore to reduce runtime crash
                return NODEFAULT
            value = self._dict_row.get(key, b'\x80')
            obj, errors = load_msgpack_with_default(value, model)
            # for error in errors:
            #     logger.warning(f'Config data inconsistent at {row.task}.{row.group}: {error}')
            if obj is NODEFAULT:
                logger.warning(f'Class "{group_ref.cls}" in "{group_ref.file}" cannot be default constructed')
                return NODEFAULT
            # no proxy on groups
            self._dict_group[key] = obj
            return obj

    def cross_get(self, task, group, arg, default=None):
        """
        Get config from other task

        Args:
            task (str):
            group (str):
            arg (str):
            default:
        """
        obj = self._cross_get_group(task, group)
        if obj is NODEFAULT:
            return default
        # get group.arg
        return getattr(obj, arg, default)

    def bound_get(self, group, arg, default=None):
        """
        Get config from bounded config groups

        Args:
            group (str):
            arg (str):
            default:

        Returns:
            Any:
        """
        try:
            obj = getattr(self, group)
            # unwrap proxy
            if type(obj) is GroupProxy:
                obj = obj._obj
            return getattr(obj, arg, default)
        except AttributeError:
            return default

    def construct_group(self, group) -> Struct:
        """
        Convert group annotation like "OpsiGeneral" to msgspec validation model

        Args:
            group (str):
        """
        with self._lock:
            # "OpsiGeneral" -> "opsi.OpsiGeneral"
            anno = self._annotations.get(group)
            if not anno:
                raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{group}'")
            nav, sep, cls = anno.partition('.')
            if not sep:
                raise DataInconsistent(f'Config annotation {self.__class__.__name__}.{group} has no dot "."')

            # get validation model
            if group in self._annotations_alasio:
                file = f'alasio/{nav}_model.py'
            else:
                file = f'{nav}/{nav}_model.py'
            model = self.mod.get_group_model(file, cls)
            if model is None:
                # details are logged
                raise DataInconsistent('Failed to load group model')

            try:
                obj = model()
            except TypeError:
                raise DataInconsistent(f'Class "{cls}" in "{file}" cannot be default constructed') from None

            return obj

    def _old_style_attribute_error(self, item):
        """
        Build the AttributeError of an attribute name containing "_"

        Old configs flattened every config arg into one attribute named
        "{Group}_{Arg}", which is ambiguous with names that are no config args
        at all, like the constant "MAP_HAS_MODE_SWITCH". The name is reported
        as an old style reference only when its group part is a group declared
        by this config, so a constant is never reported as a wrong path like
        "MAP.HAS.MODE.SWITCH".

        Args:
            item (str): Attribute name, e.g. "Campaign_Name"

        Returns:
            AttributeError:
        """
        group, sep, arg = item.partition('_')
        if sep and group in self._annotations:
            return AttributeError(
                f"'{self.__class__.__name__}' object has no attribute '{item}'. "
                f"Old config reference style detected, use self.config.{group}.{arg} instead."
            )
        return AttributeError(
            f"'{self.__class__.__name__}' object has no attribute '{item}'. "
            f"'{item}' is not a config arg of format 'Group_Arg'. "
            f"If it is a constant, read it from the class that defines it."
        )

    def register_modify(self, task, group, arg, value):
        """
        Callback function when arg gets modified

        Args:
            task (str):
            group (str):
            arg (str):
            value:
        """
        event = ConfigSetEvent(task=task, group=group, arg=arg, value=value)
        with self._lock:
            self._modified[(task, group, arg)] = event
            if self.auto_save and getattr(self._local, 'batch_depth', 0) == 0:
                self.save()

    def cross_set(self, task, group, arg, value):
        """
        Set config to other task

        Args:
            task (str):
            group (str):
            arg (str):
            value:
        """
        group_ref = self._resolve_group_ref(task, group)
        if group_ref is NODEFAULT:
            logger.warning(f'cross_set failed, no such group: "{task}.{group}"')
            return
        obj = self._cross_get_group(task, group)
        if obj is NODEFAULT:
            logger.warning(f'cross_set failed, no such group: "{task}.{group}"')
            return
        # unwrap proxy
        if type(obj) is GroupProxy:
            obj = obj._obj
        try:
            old = getattr(obj, arg)
        except AttributeError:
            logger.warning(f'cross_set failed, group "{task}.{group}" does not have arg: "{arg}"')
            return
        # same as before, no need to set
        if old == value:
            return
        # set
        try:
            setattr(obj, arg, value)
        except TypeError:
            logger.warning(f'cross_set failed, group "{task}.{group}" does not have arg: "{arg}"')
            return
        # Save under the task that owns the group row
        return self.register_modify(group_ref.task, group, arg, value)

    def _getattr(self, item):
        """
        A fallback to access unbound groups.
        Default values are available but set event will be ignored
        """
        with self._lock:
            try:
                if not item[0].isupper():
                    # not a group access
                    raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{item}'") from None

                # Reject old config style like self.config.Group_Arg
                if '_' in item:
                    raise self._old_style_attribute_error(item)
            except IndexError:
                # this shouldn't happen
                raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{item}'") from None

            obj = self.construct_group(item)
            # no proxy on unbound groups
            setattr(self, item, obj)
            # Apply config overrides
            for group, arg, value in deep_iter_depth2(self._override_config):
                self._apply_override_config(group, arg, value)
            return obj

    def save(self):
        """
        Save modifications, No need to call this method manually.
        Modifications are auto saved when you do:
            config.OpsiFleet.Fleet = 1
        """
        with self._lock:
            if not self._modified:
                return False

            events = list(self._modified.values())
            self._modified.clear()

        # config_set will log on success
        # messages = [f'{e.task}.{e.group}.{e.arg}={e.value}' for e in events]
        # messages = ', '.join(messages)
        # logger.info(f'Save config "{self.config_name}": {messages}')
        if len(events) == 1:
            success, responses = self.mod.config_set(self.config_name, events[0])
        else:
            success, responses = self.mod.config_batch_set(self.config_name, events)
        for r in responses:
            if r.error:
                logger.info(f'Failed to save config "{self.config_name}", '
                            f'key={r.task}.{r.group}.{r.arg}, error={r.error}')
        # broadcast to backend
        # What gets broadcast is the result of the write (responses), not the event that was
        # written: the listener displays config values, and the stored value is the validated
        # one, which might differ from the input.
        # A failed save has written nothing at all (the write of a batch is atomic), so there
        # is no value to broadcast: the rejected value never reaches the frontend. The
        # responses of a failed save are rollback values for the caller, not view updates.
        if success:
            backend = BackendBridge()
            if backend.inited:
                for response in responses:
                    backend.send(ConfigEvent(t='ConfigArg', v=response))

    def batch_set(self) -> BatchSetContext:
        """
        Context manager to suppress auto-save for batch modifications.
        Saves are triggered only when the outermost context exits.

        Usage:
            with config.batch_set():
                config.Group.Arg1 = 1
                config.Group.Arg2 = 2
            # Saved here
        """
        return BatchSetContext(self)

    def _apply_override_config(self, group, arg, value):
        """
        Returns:
            Any: prev value, or NODEFAULT if failed
        """
        # get group object, might get a proxy object or init an unbound group
        try:
            obj = getattr(self, group)
        except AttributeError:
            logger.warning(f'Trying to override {group}.{arg}={value} but no such group')
            return NODEFAULT
        # unwrap proxy
        if type(obj) is GroupProxy:
            obj = obj._obj
        # set arg
        try:
            prev = getattr(obj, arg)
        except AttributeError:
            logger.warning(f'Trying to override {group}.{arg}={value} but no such group.arg')
            return NODEFAULT
        try:
            setattr(obj, arg, value)
        except TypeError:
            logger.warning(f'Trying to override {group}.{arg}={value} but no such group.arg')
            return NODEFAULT
        return prev

    def _apply_override_const(self, key, value):
        """
        Returns:
            Any: prev value, or NODEFAULT if failed
        """
        try:
            prev = getattr(self, key)
        except AttributeError:
            logger.warning(f'Trying to override {key}={value} but const not exist')
            return NODEFAULT
        # set key
        setattr(self, key, value)
        return prev

    def _apply_override_config_clear(self, group, arg, value):
        """
        Restore a config arg to its original value when clearing overrides.
        If the group object does not exist, skip, as it will load the original
        value from DB when initialized later.

        Args:
            group (str): Group name
            arg (str): Arg name
            value (Any): Original value before the override
        """
        # check group object existence without triggering _getattr fallback
        obj = self.__dict__.get(group, None)
        if obj is None:
            return
        # unwrap proxy
        if type(obj) is GroupProxy:
            obj = obj._obj
        # restore arg
        try:
            setattr(obj, arg, value)
        except AttributeError:
            logger.warning(f'Trying to restore {group}.{arg}={value} but no such group.arg')
            return

    def _apply_override_const_clear(self, key):
        """
        Delete an overridden const attribute, so it naturally falls back to
        the class attribute value.

        Args:
            key (str): Const name
        """
        try:
            delattr(self, key)
        except AttributeError:
            logger.warning(f'Trying to clear override of const {key} but attribute not exist')
            return

    def override(self, **kwargs):
        """
        Permanently override config values in memory.
        - persist across init_task() calls and task_switched() checks
        - not-persist across task switch in scheduler
        - will not save to file

        Args:
            **kwargs: Key format is Group_Arg=Value, or CONST_NAME=Value

        Returns:
            tuple[dict[str, dict[str, Any]], dict[str, Any]]: prev_config, prev_const

        Usage:
            config.override(
                OpsiGeneral_DoRandomMapEvent=False,
                HOMO_EDGE_DETECT=False,
                STORY_OPTION=0
            )
            # override persists

        Note:
            This method is not thread-isolated. Overrides modify shared configuration
            objects and will be visible to all threads.
        """
        with self._lock:
            prev_config = defaultdict(dict)
            prev_const = {}
            for key, value in kwargs.items():
                if key.isupper():
                    # const override
                    prev = self._apply_override_const(key, value)
                    if prev is NODEFAULT:
                        continue
                    self._override_const[key] = value
                    prev_const[key] = prev
                else:
                    # config override
                    group, sep, arg = key.partition('_')
                    if not sep:
                        logger.warning(f'Trying to override {key}={value} but format invalid')
                        continue
                    prev = self._apply_override_config(group, arg, value)
                    if prev is NODEFAULT:
                        continue
                    self._override_config[group][arg] = value
                    prev_config[group][arg] = prev
                    # record original value on first override
                    self._override_prev_config[group].setdefault(arg, prev)

            return prev_config, prev_const

    def override_clear(self):
        """
        Clear all memory overrides and restore original DB values.
        This removes the effect of all previous override() calls.

        Note:
            This method is not thread-isolated. Overrides modify shared configuration
            objects and will be visible to all threads.
        """
        with self._lock:
            # Restore config values recorded on the first override
            for group, arg, value in deep_iter_depth2(self._override_prev_config):
                self._apply_override_config_clear(group, arg, value)
            # Delete overridden const attributes, fall back to class attributes
            for key in deep_keys_depth1(self._override_const):
                self._apply_override_const_clear(key)

            # Clear the override state and recorded rollback values
            self._override_config.clear()
            self._override_const.clear()
            self._override_prev_config.clear()

    def temporary(self, **kwargs) -> TemporaryContext:
        """
        Temporarily override config values in memory within a context.
        Restores previous values (from DB or previous overrides) upon exit.

        Args:
            **kwargs: Key format is Group_Arg=Value

        Usage:
            with config.temporary(
                OpsiGeneral_DoRandomMapEvent=False,
                HOMO_EDGE_DETECT=False,
                STORY_OPTION=0
            ):
                # override persists
            # override rollback

        Note:
            This method is not thread-isolated. Temporary overrides modify shared
            configuration objects and will be visible to all threads during the context.
        """
        return TemporaryContext(self, **kwargs)


if not TYPE_CHECKING:
    # Fool IDE type checking that config object is static (without __getattr__)
    # so they will give warnings when accessing unknown attribute
    AlasioConfigBaseAccess.__getattr__ = AlasioConfigBaseAccess._getattr
