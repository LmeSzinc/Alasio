from datetime import datetime

from msgspec import NODEFAULT, Struct
from msgspecerror import load_msgpack_with_default

from alasio.base.filter import parse_filter
from alasio.config.const import DataInconsistent
from alasio.config.entry.mod_base import ModBase
from alasio.config.entry.model import TaskItem
from alasio.config.entry.utils import validate_task_name
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.ext.cache import cached_property
from alasio.logger import logger


def _conflict_message(key, refs):
    """
    The line that names every model one row is declared with.

    Args:
        key (tuple[str, str]): (task, group) of the row.
        refs (list[ModelGroupRef]): The distinct declarations of that row.

    Returns:
        str: e.g. ``"Shared" of task "Main" is declared with different models
            "a.py:One" and "b.py:Two"``
    """
    models = [f'"{ref.file}:{ref.cls}"' for ref in refs]
    if len(models) == 2:
        listed = ' and '.join(models)
    else:
        listed = ', '.join(models[:-1]) + ' and ' + models[-1]
    return f'"{key[1]}" of task "{key[0]}" is declared with different models {listed}'


def _scheduler_group_error(task, group, group_ref, global_bind=False):
    """
    The warning message of a Scheduler group reference that breaks the index rules.

    The config generator rejects a task that references another task's Scheduler
    and a Scheduler group declared under _global_bind. An index written by hand
    or by an older generator can still reach the runtime: the declaration is
    ignored and reported with this message.

    Args:
        task (str): Task that declares the group, or "_global_bind"
        group (str): Group name
        group_ref (ModelGroupRef): Reference of the group
        global_bind (bool): True when the declaration comes from _global_bind

    Returns:
        str | None: Warning message when the declaration is invalid, else None
    """
    if not group.startswith('Scheduler'):
        return None
    if global_bind:
        return f'DataInconsistent: Global bind task should not have group "{group}"'
    if group_ref.task != task:
        return (
            f'DataInconsistent: Task "{task}" should not reference '
            f'scheduler group "{group}" of task "{group_ref.task}"'
        )
    return None


class ModScheduler(ModBase):
    """
    Scheduler
    """

    @cached_property
    def invalid_scheduler_refs(self) -> "set[tuple[str, str]]":
        """
        Declarations in the task index that break the Scheduler group rules.

        The config generator already rejects them, but an index written by hand
        or by an older generator can still reach the runtime. Each declaration
        is reported once and ignored by the schedulers and iterators.

        Returns:
            set[tuple[str, str]]: (task, group) of the ignored declarations,
                with "_global_bind" as the task of a global bind declaration
        """
        invalid = set()
        index = self.task_index_data()

        global_bind = index.get('_global_bind', None)
        if global_bind is not None:
            for group, group_ref in global_bind.group.items():
                message = _scheduler_group_error('_global_bind', group, group_ref, global_bind=True)
                if message is not None:
                    logger.warning(message)
                    invalid.add(('_global_bind', group))

        for task_name, task_ref in index.items():
            if task_name == '_global_bind':
                continue
            for group, group_ref in task_ref.group.items():
                message = _scheduler_group_error(task_name, group, group_ref)
                if message is not None:
                    logger.warning(message)
                    invalid.add((task_name, group))
        return invalid

    @cached_property
    def _dict_task_priority(self) -> "dict[str, int]":
        """
        The order of the tasks, declared by the entry of the mod.

        The declaration is read with the entry, no file of the mod is imported
        for it.

        Returns:
            dict[str, int]: key: task_name, value: priority, starting from 1,
                smaller for higher priority
        """
        return self.parse_scheduler_priority(self.entry.scheduler_priority)

    @staticmethod
    def parse_scheduler_priority(priority: str) -> "dict[str, int]":
        priority = parse_filter(priority)
        dict_priority = {}
        for i, task in enumerate(priority, start=1):
            dict_priority[task] = i
        return dict_priority

    def iter_task_groups(self, task):
        """
        Args:
            task (str):

        Yields:
            tuple[str, ModelGroupRef]:
        """
        index = self.task_index_data()
        invalid = self.invalid_scheduler_refs

        # iter global bind groups first
        global_bind = index.get('_global_bind', None)
        if global_bind is not None:
            for group, group_ref in global_bind.group.items():
                if invalid and ('_global_bind', group) in invalid:
                    continue
                yield group, group_ref

        # then task groups
        if task:
            if not validate_task_name(task):
                raise KeyError(f'Task name format invalid: "{task}"')
            try:
                task_ref = index[task]
            except KeyError:
                raise KeyError(f'No such task "{task}"')
            for group, group_ref in task_ref.group.items():
                if invalid and (task, group) in invalid:
                    continue
                yield group, group_ref

    def get_sweep_refs(self, raise_on_conflict=False):
        """
        The group references a config row is read with, keyed by storage key.

        Every task of the mod is covered: a config database belongs to one mod,
        and whether a row is broken does not depend on which task asks.

        A row is stored as (ref.task, group): the task that owns it, not the task
        that declares it. Two tasks pointing at the same row therefore name the
        same key, and the ref of its first declaration is the one kept, which is
        also the model the row is bound with. A key declared with two models maps
        to the list of those declarations: neither one is the model to write the
        row with.

        Args:
            raise_on_conflict (bool): True to raise when one row is declared with
                two models, instead of reporting it and answering the list.

        Returns:
            dict[tuple[str, str], ModelGroupRef | list[ModelGroupRef]]:
                key: (ref.task, group), _global_bind first and then the order of
                the index. The value is the ref of the row, or the list of the
                distinct refs when the row is declared with different models.

        Raises:
            DataInconsistent: A row is declared with two models and
                raise_on_conflict is set.
        """
        index = self.task_index_data()
        invalid = self.invalid_scheduler_refs

        def iter_declared():
            # _global_bind first, then the order of the index, so the first
            # declaration of a row wins exactly like the binding of init_task()
            global_bind = index.get('_global_bind', None)
            if global_bind is not None:
                for group_name, group_ref in global_bind.group.items():
                    if invalid and ('_global_bind', group_name) in invalid:
                        continue
                    yield group_name, group_ref
            for task, task_ref in index.items():
                if task == '_global_bind':
                    continue
                for group_name, group_ref in task_ref.group.items():
                    if invalid and (task, group_name) in invalid:
                        continue
                    yield group_name, group_ref

        refs = {}
        for group, ref in iter_declared():
            key = (ref.task, group)
            entry = refs.get(key)
            if entry is None:
                refs[key] = ref
                continue
            if isinstance(entry, list):
                if any((prev.file, prev.cls) == (ref.file, ref.cls) for prev in entry):
                    continue
                entry.append(ref)
                continue
            if (entry.file, entry.cls) == (ref.file, ref.cls):
                # Declared again with the same model, see _global_bind and cross
                # task references: the same row, reached from two tasks
                continue
            refs[key] = [entry, ref]

        for key, entry in refs.items():
            if not isinstance(entry, list):
                continue
            message = _conflict_message(key, entry)
            if raise_on_conflict:
                raise DataInconsistent(message)
            # The row is still declared, it just is not swept: neither model
            # is the right one to write it with
            logger.warning(f'DataInconsistent: {message}')
        return refs

    def iter_task_scheduler_group(self, dict_task_priority=None):
        """
        Args:
            dict_task_priority (dict[str, int] | None):

        Yields:
            tuple[str, ModelGroupRef]:
        """
        if not dict_task_priority:
            dict_task_priority = self._dict_task_priority
        group_name = 'Scheduler'
        # Read the property first so invalid declarations are reported once per index
        _ = self.invalid_scheduler_refs
        for task_name, task_data in self.task_index_data().items():
            if task_name not in dict_task_priority:
                continue
            model_ref = task_data.group.get(group_name, None)
            if not model_ref:
                continue
            # skip cross-task ref
            if model_ref.task != task_name:
                continue
            yield task_name, model_ref

    def get_task_schedule(
            self,
            config_name,
            dict_row: "dict[tuple[str, str], bytes]" = None,
            dict_group: "dict[tuple[str, str], Struct]" = None,
            dict_task_priority: "dict[str, int]" = None,

    ) -> "tuple[list[TaskItem], list[TaskItem]]":
        """
        Args:
            config_name:
            dict_row:
            dict_group:
            dict_task_priority:

        Returns:
            list_pending, list_waiting
        """
        if not dict_row:
            table = AlasioConfigTable(config_name)
            rows: "list[ConfigRow]" = table.select(group='Scheduler')
            dict_row = {}
            for row in rows:
                dict_row[(row.task, row.group)] = row.value

        list_pending = []
        list_waiting = []
        group_name = 'Scheduler'
        if not dict_task_priority:
            dict_task_priority = self._dict_task_priority
        now = datetime.now().astimezone()
        for task_name, model_ref in self.iter_task_scheduler_group(dict_task_priority):
            # try to get from dict_group
            if dict_group:
                group = dict_group.get((task_name, group_name), None)
            else:
                group = None

            # try to get from dict_row
            if group is None:
                model = self.get_group_model(file=model_ref.file, cls=model_ref.cls)
                if model is None:
                    continue
                value = dict_row.get((task_name, group_name), NODEFAULT)
                if value is NODEFAULT:
                    # construct a default value from model
                    try:
                        data = model()
                    except Exception as e:
                        logger.warning(
                            f'DataInconsistent: Class "{model_ref.cls}" in "{model_ref.file}" '
                            f'failed to construct: {e}')
                        continue
                else:
                    # validate value
                    data, errors = load_msgpack_with_default(value, model)
                    # for error in errors:
                    #     logger.warning(f'Config data inconsistent at {row.task}.{row.group}: {error}')
                    if data is NODEFAULT:
                        # Failed to convert
                        continue
                group = data
            # set
            try:
                if not group.Enable:
                    continue
                is_waiting = group.NextRun > now
            except AttributeError:
                # this shouldn't happen, unless Scheduler is not properly defined
                continue
            except TypeError:
                # TypeError: can't compare offset-naive and offset-aware datetimes
                continue
            if is_waiting:
                list_waiting.append(TaskItem(TaskName=task_name, NextRun=group.NextRun))
            else:
                list_pending.append(TaskItem(TaskName=task_name, NextRun=group.NextRun))

        list_waiting.sort(key=lambda x: (x.NextRun, dict_task_priority.get(x.TaskName, 0)))
        list_pending.sort(key=lambda x: dict_task_priority.get(x.TaskName, 0))
        return list_pending, list_waiting
