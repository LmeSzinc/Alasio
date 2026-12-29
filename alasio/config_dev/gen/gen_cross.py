from typing import Optional

from alasio.backport import removeprefix
from alasio.config.const import ADVANCED_NONE
from alasio.config.entry.mod_entry import ModEntry
from alasio.config_dev.gen.gen_config import ConfigGenerator, remove_stale_file
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.build_mro import MroError, build_mro
from alasio.config_dev.parse.cache_alasio import CacheAlasio
from alasio.config_dev.parse.parse_groups import GroupData
from alasio.config_dev.parse.parse_store import ParseStore
from alasio.ext.cache import cached_property
from alasio.ext.deep import deep_exist, deep_iter_depth2, deep_set
from alasio.ext.file.jsonfile import NoIndent, write_json_custom_indent
from alasio.ext.path import PathStr
from alasio.ext.path.calc import to_posix
from alasio.logger import logger


class CrossNavGenerator:
    # The entry of the generator, published on the class of the instance by
    # __init__, so a postprocess function can read it: a postprocess is called
    # with the class resolved from its __qualname__ rather than with the
    # instance, see alasio.config_dev.parse.postprocess.run_postprocess. It is
    # published on the class of the instance instead of this class because a
    # process runs several generators (the generator of the library is built
    # while a mod is generated), and each one publishes its own entry
    entry: ModEntry

    def __init__(self, entry: ModEntry):
        """
        维护带跨nav引用的数据
        model.index.json
        {nav}_i18n.json
        """
        self.entry = entry
        type(self).entry = entry
        self.root = PathStr.new(entry.root).abspath()
        self.path_config: PathStr = self.root.joinpath(entry.path_config)

        # Alasio global
        self.alasio: "Optional[CrossNavGenerator]" = CacheAlasio().get(entry)

    @cached_property
    def dict_nav_config(self):
        """
        All ParseNavConfig objects

        Returns:
            dict[str, ConfigGenerator]:
                key: nav_name
                value: generator
        """
        out = {}
        # no alasio global loading
        for folder in self.path_config.iter_folders():
            # skip hidden folder
            if folder.name.startswith('_'):
                continue
            for file in folder.iter_files(ext='.args.yaml'):
                parser = ConfigGenerator(self.entry, file)
                # alasio store uses specific generator class
                if not self.alasio and parser.nav_name == 'store':
                    parser = ParseStore(self.entry, file)
                parser.folder = folder.name
                parser.cross = self
                # nav
                nav = parser.nav_name
                if self.alasio and nav in self.alasio.dict_nav_config:
                    raise DefinitionError(
                        f'Conflict nav name: "{nav}", which is already used in alasio',
                        file=file,
                    )
                if nav in out:
                    raise DefinitionError(
                        f'Duplicate nav name: "{nav}"',
                        file=file,
                    )
                out[nav] = parser

        # one nav folder can only have one nav defined, expect for alasio internal
        if self.alasio:
            dict_folder = {}
            for nav_name, parser in out.items():
                if parser.folder in dict_folder:
                    raise DefinitionError(
                        f'Cannot define multiple nav in the same nav folder',
                        file=parser.file,
                    )
                dict_folder[parser.folder] = nav_name

        return out

    """
    Group variant
    """

    @cached_property
    def groups_data(self) -> "dict[str, GroupData]":
        out: "dict[str, GroupData]" = {}
        # insert alasio groups
        if self.alasio:
            out = self.alasio.groups_data.copy()
        # First pass: insert all groups from all navs to allow cross-nav
        # variant parents to be resolved regardless of nav iteration order
        for config in self.dict_nav_config.values():
            for group_name, group_data in config.groups_data.items():
                # group name cannot be GroupBase
                if group_name == 'GroupBase':
                    raise DefinitionError(
                        f'Group name cannot be "GroupBase"',
                        file=config.file, keys=[group_name],
                    )
                # group must be unique
                if self.alasio and group_name in self.alasio.groups_data:
                    raise DefinitionError(
                        f'Conflict group name: "{group_name}", which is already used in alasio',
                        file=config.file, keys=[group_name],
                    )
                if group_name in out:
                    raise DefinitionError(
                        f'Duplicate group name: "{group_name}"',
                        file=config.file, keys=[group_name],
                    )
                out[group_name] = group_data
        # Second pass: validate that all parents exist in the global registry
        for config in self.dict_nav_config.values():
            for group_name, group_data in config.groups_data.items():
                if self.alasio:
                    for parent in group_data.parent:
                        if parent in self.alasio.groups_data:
                            continue
                        if parent in out:
                            continue
                        raise DefinitionError(
                            f'Group {group_name} parent {parent} must be defined in one of the nav files',
                            file=config.file, keys=[group_name, 'parent'], value=parent,
                        )
        return out

    @cached_property
    def dict_group_mro(self) -> "dict[str, tuple[str, ...]]":
        """
        Returns:
            dict[str, tuple[str, ...]]:
                key: class name
                value: MRO chain
        """
        hierarchy = {}
        for group in self.groups_data.values():
            for parent in group.parent:
                if parent not in self.groups_data:
                    raise DefinitionError(
                        f'Invalid group parent: "{parent}", no such group',
                        file=group.parser.file if group.parser else '',
                        keys=[group.name, 'parent'], value=parent,
                    )
            hierarchy[group.name] = group.parent

        try:
            dict_mro = build_mro(hierarchy)
        except MroError as e:
            group = self.groups_data.get(e.cls, None)
            if group is not None:
                file = group.parser.file if group.parser else ''
                keys = [group.name, 'parent']
                value = group.parent
            else:
                file = ''
                keys = []
                value = e.cls
            raise DefinitionError(
                f'Invalid group inheritance: {e}',
                file=file, keys=keys, value=value
            ) from e
        return dict_mro

    def build_group_mro(self):
        # copy mro to group object
        for group_name, mro in self.dict_group_mro.items():
            try:
                group = self.groups_data[group_name]
            except KeyError:
                continue  # this shouldn't happen
            group.mro = mro

            # build args
            args = {}
            dashboard = ''
            for parent_name in reversed(mro):
                try:
                    parent = self.groups_data[parent_name]
                except KeyError:
                    continue  # this shouldn't happen
                if parent.parent:
                    # variant group, pick overrides only
                    args.update(parent.override_args)
                else:
                    # not a variant group
                    args.update(parent.args)
                # check if parent or any ancestor is dashboard group
                # use the last dashboard group (the first Dashboard ancestor)
                if parent.name.startswith('Dashboard'):
                    dashboard = removeprefix(parent.name, 'Dashboard')

            group.args = args
            group.dashboard = dashboard
            # The rows of the Scheduler family render in the card header, which
            # is not behind the advanced settings, so they can not be hidden.
            # Only the declaration of the group itself is checked: its level is
            # a shorthand expanded onto the args in parse_groups, never
            # inherited by a variant.
            if group.advanced != ADVANCED_NONE and 'Scheduler' in mro:
                raise DefinitionError(
                    f'Group "{group.name}" must not be advanced, '
                    f'the Scheduler rows render in the card header',
                    file=group.parser.file if group.parser else '',
                    keys=[group.name, 'advanced'], value=group.advanced)
            # Only a dashboard group has a summary row to expand under
            if group.dashboard_expand and not dashboard:
                raise DefinitionError(
                    f'Group "{group.name}" is not a dashboard group, '
                    f'"dashboard_expand" expands the args of a dashboard group',
                    file=group.parser.file if group.parser else '',
                    keys=[group.name, 'dashboard_expand'], value=group.dashboard_expand)
            # dashboard is assigned after construction, populate its args explicitly
            group.populate_dashboard()

        # build group model
        for task_name, task in self.tasks_data.items():
            for ref in task.groups.values():
                try:
                    parent_ref = self.tasks_data[ref.task].groups[ref.group]
                except KeyError:
                    raise DefinitionError(
                        f'Invalid cross-task group reference: {ref.task}.{ref.group}, no such group',
                        file=task.parser.tasks_file, keys=[task_name, 'groups'], value=ref)
                if not ref.model:
                    ref.model = parent_ref.model
            for card in task.displays.values():
                for ref in card.groups.values():
                    # validate if display_group refs a task group.
                    try:
                        parent_ref = self.tasks_data[ref.task].groups[ref.group]
                    except KeyError:
                        raise DefinitionError(
                            f'Invalid cross-task display reference: {ref.task}.{ref.group}, no such group',
                            file=task.parser.tasks_file, keys=[task_name, 'displays'], value=ref)
                    if not ref.model:
                        ref.model = parent_ref.model

        # build card info
        for task_name, task in self.tasks_data.items():
            for card in task.displays.values():
                info = card.raw_info
                if info in card.groups:
                    group = card.groups[info]
                    info = group.model
                card.info = info
                if card.info not in self.groups_data:
                    raise DefinitionError(
                        f'Invalid display info group: {card.info}, no such group',
                        file=task.parser.tasks_file, keys=[task_name, 'displays'], value=card.info)

    """
    Cross-nav helpers
    """

    @cached_property
    def dict_nav_model_parents(self):
        """
        Base classes of a model file that are declared in another nav.

        The class of a group is generated in the model file of the nav that
        declares the group, so inheriting it makes the model file of the child
        nav depend on the model file of the parent nav.

        Returns:
            dict[str, list[tuple[str, str, str]]]:
                key: nav name
                value: list of (group name, parent group name, parent nav name)
        """
        out = {}
        for config in self.dict_nav_config.values():
            for group_name, group in config.groups_data.items():
                for parent in group.parent:
                    # a dashboard or alasio group is exported by the group module
                    if config.get_inherit_name(parent) != parent:
                        continue
                    parent_group = self.groups_data.get(parent, None)
                    if parent_group is None or parent_group.parser is None:
                        # unknown parent, reported by dict_group_mro
                        continue
                    parent_nav = parent_group.parser.nav_name
                    if parent_nav == config.nav_name:
                        continue
                    out.setdefault(config.nav_name, []).append((group_name, parent, parent_nav))
        return out

    def _raise_nav_model_cycle(self, cycle):
        """
        Report a cycle between the model files of the navs.

        Args:
            cycle (list[str]): Nav names of the cycle, the first one repeated at the end

        Raises:
            DefinitionError: Always
        """
        # the nav folders are iterated in the filesystem order, report the
        # cycle from the same nav whatever nav the search started from
        body = cycle[:-1]
        start = body.index(min(body))
        body = body[start:] + body[:start]
        cycle = body + [body[0]]
        nav = cycle[0]
        child = cycle[-2]
        group_name = ''
        for name, _, parent_nav in self.dict_nav_model_parents[child]:
            if parent_nav == nav:
                group_name = name
                break
        raise DefinitionError(
            f'Circular model inheritance between navs: {" -> ".join(cycle)}',
            file=self.dict_nav_config[child].file,
            keys=[group_name, 'parent'], value=nav)

    def validate_nav_model_parents(self):
        """
        Reject a cycle between the model files of the navs.

        The groups of a nav can not inherit in a cycle, the MRO check rejects
        that, but the navs can: nav1.Gems inherits nav2.Campaign while
        nav2.Other inherits nav1.Gems. The two model files would import each
        other, so neither could be imported with a plain import.

        Raises:
            DefinitionError: The model files of the navs form a cycle
        """
        graph = {
            nav: [parent_nav for _, _, parent_nav in refs]
            for nav, refs in self.dict_nav_model_parents.items()
        }
        # navs whose every parent has been visited
        visited = set()
        for start in graph:
            if start in visited:
                continue
            # the navs being visited, from the start to the current one
            path = [start]
            # index of each nav of the path
            index = {start: 0}
            while path:
                nav = path[-1]
                # parents of the current nav not visited yet, a parent already on
                # the path is a cycle
                pending = [
                    parent_nav for parent_nav in graph.get(nav, ())
                    if parent_nav not in visited
                ]
                for parent_nav in pending:
                    if parent_nav in index:
                        self._raise_nav_model_cycle(path[index[parent_nav]:] + [parent_nav])
                if not pending:
                    # every parent is visited, so is this nav
                    visited.add(path.pop())
                    del index[nav]
                    continue
                # go deeper into the first parent not visited yet
                index[pending[0]] = len(path)
                path.append(pending[0])

    """
    Generate model.index.json
    """

    @cached_property
    def model_index_file(self):
        return self.path_config.joinpath('_index/model.index.json')

    @cached_property
    def model_index_data(self):
        """
        The loading plan of the model files: what each file needs injected.

        A model file inheriting a base class of another nav imports it with a
        guarded relative import, so a loader can inject the class and skip the
        import. This file is the plan: every model file of the mod, with the
        classes to inject into it and the file they come from.

        The order is a dependency order: a file always comes after the files it
        imports from, so a loader may also follow the key order.

        Returns:
            dict[str, dict[str, list[str]]]:
                key: model file, relative to path_config
                value: {model file to inject from: [class name]}, empty for a
                    file inheriting nothing of this mod

        Raises:
            DefinitionError: A model file is outside path_config, or the navs
                inherit from each other in a cycle
        """
        # model files on disk, the yaml of a nav without a model makes no file
        dict_file = {}
        for nav_name, config in self.dict_nav_config.items():
            if not config.model_file.exists():
                continue
            file = config.model_file.subpath_to(self.path_config)
            if file is None:
                raise DefinitionError(
                    f'model_file is not a subpath of root, model_file={config.model_file}, '
                    f'root={self.path_config}', file=config.file)
            dict_file[nav_name] = to_posix(file)

        out = {}

        def visit(nav_name, stack):
            if nav_name in out:
                return
            if nav_name in stack:
                start = stack.index(nav_name)
                raise DefinitionError(
                    f'Circular model inheritance between navs: '
                    f'{" -> ".join(stack[start:] + [nav_name])}',
                    file=self.dict_nav_config[nav_name].file)
            stack.append(nav_name)
            row = {}
            # {parent nav: [class name]}, sorted by the parent nav name
            for parent_nav, names in self.dict_nav_config[nav_name].parent_imports.items():
                if parent_nav not in dict_file:
                    # the parent nav has no model file, this shouldn't happen
                    raise DefinitionError(
                        f'Model of nav "{parent_nav}" does not exist, '
                        f'which is inherited by nav "{nav_name}"',
                        file=self.dict_nav_config[nav_name].file)
                visit(parent_nav, stack)
                # one line per imported file, the names are short
                row[dict_file[parent_nav]] = NoIndent(list(names))
            stack.pop()
            out[dict_file[nav_name]] = row

        for nav_name in dict_file:
            visit(nav_name, [])
        return out

    def generate_model_index(self, gitadd=None):
        """
        Write model.index.json, or remove it when there is no model file.
        """
        data = self.model_index_data
        file = self.model_index_file
        if data:
            op = write_json_custom_indent(file, data, skip_same=True)
            if op:
                logger.info(f'Write file {file}')
                if gitadd:
                    gitadd.stage_add(file)
        else:
            # no model file of this mod, the plan of the previous generation is stale
            remove_stale_file(file, gitadd)

    """
    Generate task.index.json
    """

    @cached_property
    def dict_group_ref(self):
        """
        convert group name to where the msgspec model class is defined

        The class of a group is generated in the model file of the nav that
        declares the group, a nav inheriting a base of another nav imports it.

        Returns:
            dict[str, dict[str, str]]:
                key: {group_name}
                value: {'file': file, 'cls': class_name}
        """
        out = {}
        if self.alasio:
            out = self.alasio.dict_group_ref
        for config in self.dict_nav_config.values():
            file = config.model_file.subpath_to(self.path_config)
            if file is None:
                raise DefinitionError(
                    f'model_file is not a subpath of root, model_file={config.model_file}, '
                    f'root={self.path_config}')
            file = to_posix(file)
            # build model reference
            for group_name in config.groups_data:
                out[group_name] = {'file': file, 'cls': group_name}

        return out

    @cached_property
    def tasks_data(self):
        out = {}
        if self.alasio:
            # copy, the tasks of this mod are added below: the dict of the
            # library is its own cache, shared by every mod of the process
            out = dict(self.alasio.tasks_data)
        for config in self.dict_nav_config.values():
            for task_name, task_data in config.tasks_data.items():
                # task name must be unique
                if self.alasio and task_name in self.alasio.model_data:
                    raise DefinitionError(
                        f'Conflict task name: "{task_name}", which is already used in alasio',
                        file=config.tasks_file, keys=task_name,
                    )
                if task_name in out:
                    raise DefinitionError(
                        f'Duplicate task name: "{task_name}"',
                        file=config.tasks_file, keys=task_name,
                    )
                out[task_name] = task_data
        return out

    @cached_property
    def model_data(self):
        """
        Returns:
             dict[str, dict[str, dict[str, str]]]:
                key: {task_name}.{group_name}
                value: {'file': file, 'cls': class_name, 'task': ref_task_name}
                    which indicates:
                    - read config from task={ref_task_name} and group={group_name}
                    - validate with model file={file}, class {class_name}
                model_data have extra key '_global_bind'
        """
        out = {}
        global_bind = {}
        # load alasio global_bind only
        if self.alasio:
            global_bind = self.alasio.model_data.get('_global_bind', {})
        all_groups = set()
        _ = self.tasks_data
        for config in self.dict_nav_config.values():
            for task_name, task in config.tasks_data.items():
                # task name must be unique
                if self.alasio and task_name in self.alasio.model_data:
                    raise DefinitionError(
                        f'Conflict task name: "{task_name}", which is already used in alasio',
                        file=config.tasks_file, keys=task_name,
                    )
                if task_name in out:
                    raise DefinitionError(
                        f'Duplicate task name: "{task_name}"',
                        file=config.tasks_file, keys=task_name,
                    )
                # generate groups
                for group_name, group in task.groups.items():
                    if group.task:
                        # reference {ref_task_name}.{group_name}
                        ref_task = group.task
                    else:
                        # reference task self
                        ref_task = task_name
                    # check if group exists
                    try:
                        ref = self.dict_group_ref[group.model]
                    except KeyError:
                        raise DefinitionError(
                            f'No such group model "{group.model}"',
                            file=config.tasks_file, keys=[task_name, 'groups', group.group], value=group.model
                        )
                    # copy ref, set ref_task
                    ref = {k: v for k, v in ref.items()}
                    ref['task'] = ref_task
                    deep_set(out, [task_name, group.group], ref)
                    # add global bind
                    if task.global_bind:
                        if group_name in global_bind:
                            raise DefinitionError(
                                f'Duplicate global bind group: {group_name}',
                                file=config.tasks_file, keys=[task_name, 'groups']
                            )
                        if group_name in all_groups:
                            raise DefinitionError(
                                f'Global bind group "{group_name}" is already used by non global bind, '
                                f'maybe remove the use of non global bind?'
                            )
                        global_bind[group_name] = ref
                    else:
                        if group_name in global_bind:
                            raise DefinitionError(
                                f'Group "{group_name}" is already global bind, '
                                f'maybe remove the use of non global bind?'
                            )
                        all_groups.add(group_name)

        # check if {ref_task_name}.{group_name} reference has corresponding value
        for _, group, ref in deep_iter_depth2(out):
            ref_task = ref['task']
            if deep_exist(out, [ref_task, group]):
                continue
            if self.alasio and deep_exist(self.alasio.model_data, [ref_task, group]):
                continue
            raise DefinitionError(
                f'Cross-task group ref does not exist: {ref_task}.{group}',
            )

        # add _global_bind
        # move dashboard groups to the end, to reduce diff complexity when adding new groups
        groups = {}
        for group_name, ref in global_bind.items():
            if ref.get('task') != 'Dashboard':
                groups[group_name] = ref
        for group_name, ref in global_bind.items():
            if ref.get('task') == 'Dashboard':
                groups[group_name] = ref
        global_bind = groups
        out['_global_bind'] = global_bind

        return out

    @cached_property
    def dict_intask_group(self):
        """
        The groups of each task, read from the groups bound to the task itself.

        A plain dict, not a defaultdict: a caller that looks up a task which is
        not in the mod must get a KeyError it can report, instead of an empty
        set that reads as a task without groups.

        Returns:
            dict[str, set[str]]:
                key: task_name
                value: A set of group name in task
        """

        def iter_model_data():
            if self.alasio:
                yield from deep_iter_depth2(self.alasio.model_data)
            yield from deep_iter_depth2(self.model_data)

        out = {}
        for task_name, group_name, ref in iter_model_data():
            # drop _global_bind
            if task_name.startswith('_'):
                continue
            # the task exists even when every group of it comes from another
            # task: a task without own group is an empty set, not an unknown task
            group_set = out.setdefault(task_name, set())
            try:
                task = ref['task']
            except KeyError:
                # this shouldn't happen, because ref is generated
                raise DefinitionError(f'Group ref of {task_name}.{group_name} does not have "task": {ref}')
            if task_name != task:
                # skip cross task ref
                continue
            group_set.add(group_name)
        return out

    """
    Generate {nav}_config.json
    """

    def _resolve_info_i18ngroup(self, group):
        """
        For a variant group without override_i18n, find the ancestor whose
        _info should be used. Returns the first ancestor with override_i18n=True
        along the MRO chain, or the root of the MRO chain if none found.

        Args:
            group (GroupData): The variant group

        Returns:
            str: Ancestor group name to use for _info
        """
        for parent_name in group.mro:
            if parent_name == group.name:
                continue
            parent = self.groups_data.get(parent_name)
            if parent is not None and parent.override_i18n:
                return parent_name
        # Fall back to the last in MRO (root/base group)
        if group.mro:
            return group.mro[-1]
        return group.name

    def _generate_nav_config_json(self, config: ConfigGenerator):
        """
        Generate {nav}_config.json from one nav config

        Returns:
            dict[str, dict[str, dict]]:
                key: {card_name}.{group_name}.{arg_name}
                value:
                    {"group": group, "arg": "_info"} for _info
                    {"task": task, "group": group, "arg": arg, **ArgData.to_dict()} for normal args
                        which is arg path appended with ArgData
        """
        out = {}
        for task_name, task in config.tasks_data.items():
            for card_name, card in task.displays.items():
                # check if card.info valid
                if card.info not in self.groups_data:
                    raise DefinitionError(f'No such group "{card.info}"',
                                          file=config.file, keys=[task_name, 'displays'], value=card)
                # gen _info
                if config.nav_name != 'dashboard':
                    # No card._info in dashboard, for simpler data structure
                    row = {'group': card.info, 'arg': '_info', 'card': card_name}
                    # resolve group._info
                    info_group = self.groups_data[card.info]
                    if info_group.parent and not info_group.override_i18n and not info_group.dashboard:
                        i18ngroup = self._resolve_info_i18ngroup(info_group)
                        if i18ngroup and i18ngroup != card.info:
                            # group._info does not have i18ngroup, it just uses group to indicate
                            row['group'] = i18ngroup
                    deep_set(out, keys=[card_name, '_info'], value=NoIndent(row))
                # gen args
                for group_name, ref in card.groups.items():
                    group = self.groups_data[ref.model]
                    args = {}
                    if group.dashboard:
                        # group_name is the display key of the task group, which
                        # may alias another model; the i18n entry follows the model
                        info = {'group': ref.model, 'arg': '_info', 'dashboard': group.dashboard}
                        if group.dashboard_color:
                            info['dashboard_color'] = group.dashboard_color
                        if group.dashboard_expand:
                            # The card expands the args of the group below its
                            # summary row, the dialog stays as it is
                            info['dashboard_expand'] = True
                        if group.advanced != ADVANCED_NONE:
                            # The summary row is the only row a dashboard group
                            # shows: the level of the group is a shorthand that
                            # reaches it like it reaches the args of a plain group
                            info['advanced'] = group.advanced
                        args['_info'] = NoIndent(info)
                    for arg_name, arg in group.args.items():
                        if arg.hide:
                            continue
                        row = {'task': ref.task, 'group': ref.group, 'arg': arg_name}
                        if ref.group != ref.model:
                            row['cls'] = ref.model
                        # i18ngroup
                        i18ngroup = ref.model
                        if group.parent:
                            i18ngroup = ''
                            for parent_name in group.mro:
                                try:
                                    parent = self.groups_data[parent_name]
                                except KeyError:
                                    continue
                                if arg_name in parent.override_args:
                                    i18ngroup = parent.name
                                    break
                        if i18ngroup and i18ngroup != ref.group:
                            row['i18ngroup'] = i18ngroup

                        row.update(arg.to_dict())
                        args[arg_name] = row
                        # arg data post-process: the value and the option list stay
                        # one line each
                        for key in ['value', 'option']:
                            if key in row:
                                row[key] = NoIndent(row[key])
                        option_dict = row.get('option_dict')
                        if option_dict:
                            row['option_dict'] = {k: NoIndent(v) for k, v in option_dict.items()}
                        option_group = row.get('option_group')
                        if option_group:
                            row['option_group'] = {k: NoIndent(v) for k, v in option_group.items()}
                        levels = row.get('levels')
                        if levels:
                            # A level holds its tables from the most specific
                            # match to the fallback, the keys of a table one line
                            # each (NoIndent, a key and its candidates stay
                            # together): the detail table of a research filter
                            # has sixty keys, one object per key on four lines is
                            # unreadable
                            row['levels'] = [
                                {
                                    'name': level['name'],
                                    'option': [
                                        {
                                            'match': NoIndent(table['match']),
                                            'option': {
                                                key: NoIndent(candidates)
                                                for key, candidates in table['option'].items()
                                            },
                                        }
                                        for table in level['option']
                                    ],
                                }
                                for level in levels
                            ]
                    # add args
                    for arg_name, row in args.items():
                        deep_set(out, keys=[card_name, group_name, arg_name], value=row)

        # store in config object, so other methods can reuse
        config.config_data = out
        return out

    def generate_config_json(self, gitadd=None):
        """
        Generate {nav}_config.json for all nav
        """
        for config in self.dict_nav_config.values():
            data = self._generate_nav_config_json(config)
            # {nav}_i18n.json
            file = config.config_file
            if data:
                op = write_json_custom_indent(file, data, skip_same=True)
                if op:
                    logger.info(f'Write file {file}')
                    if gitadd:
                        gitadd.stage_add(file)
            else:
                # no card in this nav, the config json of the previous generation is stale
                remove_stale_file(file, gitadd)
