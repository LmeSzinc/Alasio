from collections import defaultdict

from msgspec import ValidationError

from alasio.config.const import ADVANCED_MODIFIED
from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import MOD_FOLDERS, ModEntry
from alasio.config.entry.model import ConfigSetEvent
from alasio.config.entry.utils import validate_nav_name
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.ext.deep import *
from alasio.ext.file.msgspecfile import deepcopy_msgpack
from alasio.ext.path.calc import joinnormpath
from alasio.logger import logger


class ModLoader:
    def __init__(self, root=None, mod_folders=None):
        """
        Args:
            root (PathStr): Absolute path to run path
            mod_folders (tuple[str, ...]): Folders next to the root that may
                hold a mod, see MOD_FOLDERS. Defaults to None, the
                folders of the library
        """
        if root is None:
            root = env.PROJECT_ROOT
        self.root = root
        if mod_folders is None:
            # dynamic use, just maybe someone want to monkeypatch it
            mod_folders = MOD_FOLDERS
        self.mod_folders = mod_folders

    @cached_property
    def self_mod(self):
        """
        The mod declared by the project root itself, when it declares one.

        Returns:
            Mod | None:
        """
        entry = ModEntry(self.root)
        try:
            # the declaration is read here, so a broken one is reported at
            # startup instead of at the first use of the mod
            _ = entry.data
        except FileNotFoundError:
            # the project root is not a mod, the mods next to it are
            return None
        return Mod(entry)

    @cached_property
    def dict_mod(self):
        """
        The mods of the library: the project root itself and the folders
        declared by MOD_FOLDERS that hold a valid declaration.

        A folder without ``module/config/_index/mod_entry.yaml`` is not a mod
        and is skipped, a folder that declares one is a mod whether or not its
        config index is generated. A folder whose declaration cannot be read
        is reported and skipped: one broken mod must not take the backend
        down.

        Returns:
            dict[str, Mod]:
                key: mod_name
                value: Mod
        """
        out = {}

        # add self mod
        self_mod = self.self_mod
        if self_mod:
            out[self_mod.name] = self_mod

        # add sub mods
        for folder in self.mod_folders:
            root = joinnormpath(env.PROJECT_ROOT, folder)
            entry = ModEntry(root)
            # the declaration is read here, so a broken one is reported now
            # instead of at the first use of the mod
            if not entry.validate():
                continue
            name = entry.name
            # No duplicate or nested mod
            if name in out:
                continue
            # set
            mod = Mod(entry)
            out[name] = mod

        return out

    def show(self):
        """
        ModLoader(root="E:/ProgramData/Pycharm/Alasio", mod=1):
        - Mod(name="alasio", root="E:/ProgramData/Pycharm/Alasio/alasio", nav=2, card=10, task=5, com=2)

        Returns:
            list[str]:
        """
        mod = len(self.dict_mod)
        lines = [
            'Show all mods',
            f'{self.__class__.__name__}(root="{self.root.to_posix()}", mod={mod}):',
            f'self_mod: {self.self_mod}',
        ]
        for entry in self.dict_mod.values():
            lines.append(f'- {entry}')
        text = '\n'.join(lines)
        logger.info(text)
        return lines

    def build(self):
        """
        Build all mods
        """
        _ = self.dict_mod
        self.show()

    def get_gui_nav(self, mod_name, lang):
        """
        Get the data to display as GUI navigation

        Args:
            mod_name (str):
            lang (str): GUI language to read, taken as is

        Returns:
            dict[str, dict[str, dict]]:
                key: {nav_name}.{card_name}
                value:
                    {"i18n": name} for normal cards
                    {"i18n": name, "scheduler": True} for cards with scheduler
                    {"i18n": name, "advanced": True} for cards whose settings
                        are all advanced (generated statically, the frontend
                        overrides it with the live arg data of the shown nav)
        Raises:
            KeyError:
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            # raise KeyError(f'No such mod: "{mod_name}"') from None
            return {}

        data = mod.nav_index_data()
        out = defaultdict(dict)
        for nav_name, card_name, meta in deep_iter_depth2(data):
            # Copy the whole meta, so scheduler and future attributes pass
            # through unchanged, only the i18n gets flattened.
            row = dict_copy(meta)
            name = deep_get(row, ['i18n', lang])
            if name is None:
                # no such language, use key as name
                name = nav_name if card_name == '_info' else card_name
            # flatten i18n: keep the name of the requested language only
            row['i18n'] = name
            out[nav_name][card_name] = row
        return out

    def get_gui_config(self, mod_name, config_name, nav_name, lang):
        """
        Args:
            mod_name (str):
            config_name (str):
            nav_name (str):
            lang (str): GUI language to read, taken as is: the caller resolves
                it against the gui_language of the mod

        Returns:
            dict[str, dict[str, dict]]: The view of the nav, keyed by
                {card_name}.{group_name}.{arg_name}:
                {"_info": {"nav": nav_name}} names the nav the view belongs to:
                    the ConfigArg topic keeps the previous snapshot while a nav
                    switch is in flight, so a snapshot may only drive the state
                    of its own nav. The key is metadata like the `_info` rows of
                    a card or a group, consumers skip it.
                {"group": group_name, "arg": "_info"} for the _info row of a card
                {"task": task, "group": group_name, "arg": arg_name, ...} for
                    normal rows: the generated row, the translation of the nav's
                    i18n merged in and `value` replaced by the user setting
                {} for an unknown mod or nav
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            # raise KeyError(f'No such mod: "{mod_name}"') from None
            return {}
        if not validate_nav_name(nav_name):
            # raise KeyError(f'Nav name format invalid: "{nav_name}"')
            return {}

        # prepare output dict
        config_index_data = mod.config_index_data()
        try:
            nav_ref = config_index_data[nav_name]
        except KeyError:
            # raise KeyError(f'No such nav: "{mod_name}"') from None
            return {}
        out = mod.nav_config_json(nav_ref.file)
        # copy as output, so we can safely modify
        out = deepcopy_msgpack(out)

        # prepare i18n reference
        i18n = {}
        for file in nav_ref.i18n:
            group_i18n = mod.nav_i18n_json(file)
            i18n.update(group_i18n)
        # prepare config
        config = mod.config_read(config_name, nav_ref.config)

        # _info at depth2
        # group.arg at depth3
        for _, name, group_data in deep_iter_depth2(out):

            # card info
            if name == '_info':
                try:
                    group_name = group_data['group']
                    arg_name = group_data['arg']
                except KeyError:
                    # this shouldn't happen
                    continue
                # insert i18n, a missing translation leaves the row as it is
                i18n_data = deep_get(i18n, [group_name, arg_name, lang])
                if i18n_data:
                    try:
                        group_data.update(i18n_data)
                    except TypeError:
                        # this shouldn't happen, as i18n_data should be dict
                        pass
                continue

            # normal args
            for arg_data in deep_values_depth1(group_data):
                try:
                    task_name = arg_data.get('task', '')
                    group_name = arg_data['group']
                    arg_name = arg_data['arg']
                except KeyError:
                    # this shouldn't happen
                    continue
                i18n_group = arg_data.get('i18ngroup', group_name)
                # insert i18n, a missing translation leaves the row as it is
                i18n_data = deep_get(i18n, [i18n_group, arg_name, lang])
                if i18n_data:
                    try:
                        arg_data.update(i18n_data)
                    except TypeError:
                        # this shouldn't happen, as i18n_data should be dict
                        pass

                # insert config
                if arg_name == '_info':
                    continue
                try:
                    value = deep_get_with_error(config, keys=[task_name, group_name, arg_name])
                except KeyError:
                    # this shouldn't happen
                    logger.warning(f'DataInconsistent: Missing config of "{task_name}.{group_name}.{arg_name}" '
                                   f'when getting mod="{mod_name}", nav="{nav_name}"')
                    continue
                # An advanced row that shows a changed value keeps the default the
                # generated config declares, so the frontend can tell a change from
                # the default while the advanced settings are closed. Level 2 rows
                # never show a change early, so they need no default.
                if arg_data.get('advanced') == ADVANCED_MODIFIED:
                    arg_data['default'] = arg_data.get('value')
                arg_data['value'] = value

        # The nav the view belongs to, see the Returns of this function
        out['_info'] = {'nav': nav_name}
        return out

    def gui_config_set(self, mod_name, config_name, task_name, group_name, arg_name, value):
        """
        See Mod.config_set()

        Args:
            mod_name (str):
            config_name (str):
            task_name (str):
            group_name (str):
            arg_name (str):
            value (Any):

        Returns:
            tuple[bool, list[ConfigSetEvent]]:
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            raise ValidationError(f'No such mod: "{mod_name}"') from None

        event = ConfigSetEvent(task=task_name, group=group_name, arg=arg_name, value=value)
        success, responses = mod.config_set(config_name, event, post_edit=True)
        return success, responses

    def gui_config_batch_set(self, mod_name, config_name, events):
        """
        Set multiple config values in one atomic batch.
        See ModConfig.config_batch_set()

        Args:
            mod_name (str):
            config_name (str):
            events (list[ConfigSetEvent]):

        Returns:
            tuple[bool, list[ConfigSetEvent]]:
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            raise ValidationError(f'No such mod: "{mod_name}"') from None

        return mod.config_batch_set(config_name, events, post_edit=True)

    def gui_config_reset(self, mod_name, config_name, task_name, group_name, arg_name):
        """
        Reset config arg to default value.
        See Mod.config_reset()

        Args:
            mod_name (str):
            config_name (str):
            task_name (str):
            group_name (str):
            arg_name (str):

        Returns:
            ConfigSetEvent | None:
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            logger.warning(f'No such mod: "{mod_name}"')
            return None

        event = ConfigSetEvent(task=task_name, group=group_name, arg=arg_name, value=None)
        response = mod.config_reset(config_name, event)
        return response

    def gui_config_group_reset(self, mod_name, config_name, task_name, group_name):
        """
        Reset an entire group and return all args' reset events.
        See Mod.config_group_reset()

        Args:
            mod_name (str):
            config_name (str):
            task_name (str):
            group_name (str):

        Returns:
            list[ConfigSetEvent]:
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            logger.warning(f'No such mod: "{mod_name}"')
            return []

        event = ConfigSetEvent(task=task_name, group=group_name, arg='', value=None)
        return mod.config_group_reset(config_name, event)

    def gui_config_group_batch_reset(self, mod_name, config_name, list_task_group):
        """
        Batch reset entire groups and return all args' reset events.
        See Mod.config_group_batch_reset()

        Args:
            mod_name (str):
            config_name (str):
            list_task_group (list[tuple[str, str]]): list of (task_name, group_name)

        Returns:
            list[ConfigSetEvent]:
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            logger.warning(f'No such mod: "{mod_name}"')
            return []

        # convert dict to ConfigSetEvent
        events = [ConfigSetEvent(task=task_group[0], group=task_group[1], arg='', value=None)
                  for task_group in list_task_group]
        return mod.config_group_batch_reset(config_name, events)

    def get_queue_i18n(self, mod_name, lang):
        """
        Get the display name of every task of the task queue.

        Args:
            mod_name (str):
            lang (str): GUI language to read, taken as is: the caller resolves
                it against the gui_language of the mod

        Returns:
            dict[str, str]:
                key: {task_name}
                value: name of the task in the requested language, the task
                    name itself when the language has no translation
        """
        try:
            mod = self.dict_mod[mod_name]
        except KeyError:
            logger.warning(f'No such mod: "{mod_name}"')
            return {}
        # {task_name}.{lang}=i18n -> {task_name}=i18n
        data = mod.queue_index_data()
        return {task: i18n.get(lang, task) for task, i18n in deep_iter_depth1(data)}


MOD_LOADER = ModLoader(env.PROJECT_ROOT)
