from typing import Iterator

from alasio.config_dev.format.format_yaml import yaml_formatter
from alasio.config_dev.gen.gen_config import ConfigGenerator, remove_stale_file
from alasio.config_dev.gen.gen_cross import CrossNavGenerator
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.parse_advanced_utils import ADVANCED_LEVELS, convert_advanced
from alasio.ext.cache import cached_property
from alasio.ext.deep import deep_get, deep_keys_depth1, deep_set
from alasio.ext.file.jsonfile import ValueProxy
from alasio.ext.file.msgspecfile import read_msgspec
from alasio.ext.file.yamlfile import read_yaml, write_yaml
from alasio.logger import logger


def _advanced_level(value) -> int:
    """
    Read the "advanced" value of a generated row as its level

    Args:
        value: Value of the generated payload, a level or a legacy bool

    Returns:
        int: 0 for a plain row, 1 or 2 for an advanced one
    """
    value = convert_advanced(value)
    if type(value) is int and value in ADVANCED_LEVELS:
        return value
    return 0


def _unwrap(value):
    """
    Unwrap a NoIndent proxy of the generated payload

    Args:
        value: Value of the generated payload, a proxy or a plain value

    Returns:
        The plain value behind a ValueProxy, the value itself otherwise
    """
    return value.value if isinstance(value, ValueProxy) else value


def _card_is_fully_advanced(data: dict) -> bool:
    """
    Whether a card shows nothing but its advanced settings

    Read from the generated payload of the card in {nav}_config.json: a group
    has a setting in plain sight unless every row has a level above 0. The
    level a group of {nav}.args.yaml declares is a shorthand, its rows already
    carry the level in the generated config. The frontend folds such a card
    into one bar, see cardIsFullyAdvanced().

    A dashboard group shows no arg row: its summary row is the generated `_info`
    row of the group, which carries the level of the group.

    A card with a Scheduler group is never fully advanced: its header keeps
    Enable and NextRun on screen while the toggle is closed.

    Args:
        data (dict): Payload of one card of {nav}_config.json

    Returns:
        bool: True when the card has advanced rows and no row in plain sight
    """
    if any(group == 'Scheduler' for group in data):
        return False
    has_advanced = False
    for group_name, group in data.items():
        if group_name.startswith('_'):
            continue
        group = _unwrap(group)
        if not isinstance(group, dict):
            continue
        info = _unwrap(group.get('_info', None))
        if isinstance(info, dict) and info.get('dashboard'):
            rows = (info,)
        else:
            rows = (
                arg for arg_name, arg in group.items()
                if not arg_name.startswith('_')
            )
        for row in rows:
            row = _unwrap(row)
            if not isinstance(row, dict):
                continue
            if _advanced_level(row.get('advanced', 0)) == 0:
                return False
            has_advanced = True
    return has_advanced


class GenNavIndex(CrossNavGenerator):
    """Generator for nav.index.json."""

    @cached_property
    def nav_index_file(self):
        return self.path_config.joinpath('_index/nav.index.json')

    @cached_property
    def dict_group_name_i18n(self):
        """
        Returns:
            dict[str, dict[str, str | list[str]]]:
                key: {group_name}.{lang}
                value: translation, a list of lines if the name has multiple lines
        """
        out = {}

        def iter_configs() -> "Iterator[ConfigGenerator]":
            yield from self.dict_nav_config.values()
            if self.alasio:
                yield from self.alasio.dict_nav_config.values()

        for config in iter_configs():
            for group_name, group_data in config.i18n_data.items():
                # get "name" from a nested i18n dict
                for lang in self.entry.gui_language:
                    name = deep_get(group_data, keys=['_info', lang, 'name'], default=group_name)
                    deep_set(out, [group_name, lang], name)

        # Resolve variant groups that inherit _info from ancestors
        for group_name, group in self.groups_data.items():
            if group_name in out:
                continue  # already has its own _info entry
            if not group.parent:
                continue  # not a variant, should have _info already
            i18ngroup = self._resolve_info_i18ngroup(group)
            if i18ngroup and i18ngroup in out:
                # Copy the ancestor's name for each language
                for lang, name in out[i18ngroup].items():
                    deep_set(out, [group_name, lang], name)

        return out

    @cached_property
    def nav_order_file(self):
        return self.path_config.joinpath('_index/nav.order.yaml')

    @cached_property
    def nav_order_data(self):
        """
        data of nav.order.yaml

        nav.order.yaml defines the order of nav.
        GenNavIndex will maintain its data structure, adding new nav and removing old nav,
        then write to file if content changed.

        File content is like:
            alas:
            general:
            reward:
            daily:

        Returns:
            dict[str, None]:
                key: nav_name, ordered by existing file order then new navs appended
        """
        current_navs = {}
        for nav_name, config in self.dict_nav_config.items():
            # skip dashboard
            if nav_name == 'dashboard':
                continue
            # skip empty nav
            if not config.tasks_data:
                continue
            current_navs[nav_name] = None

        old = read_yaml(self.nav_order_file)
        out = {}
        for nav_name in deep_keys_depth1(old):
            if nav_name in current_navs:
                # respect pre-defined nav order
                out[nav_name] = None
            # else: drop old nav
        # add new nav
        for nav_name in sorted(current_navs):
            if nav_name not in out:
                out[nav_name] = None
        return out

    def generate_nav_order(self, gitadd=None):
        """
        Write nav.order.yaml if content changed, then format with yaml_formatter.
        """
        data = self.nav_order_data
        file = self.nav_order_file
        if data:
            op = write_yaml(file, data, skip_same=True, formatter=yaml_formatter)
            if op:
                logger.info(f'Write file {file}')
                if gitadd:
                    gitadd.stage_add(file)
        else:
            # no nav to order, the order of the previous generation is stale
            remove_stale_file(file, gitadd)

    @cached_property
    def nav_index_data(self):
        """
        data of nav.index.json

        Returns:
            dict[str, dict[str, dict[str, Any]]]:
                key: {nav_name}.{card_name}
                value:
                    {"scheduler": True, "i18n": {lang: name}} for cards with scheduler
                    {"advanced": True, "i18n": {lang: name}} for cards whose
                        settings are all advanced
                    {"i18n": {lang: name}} for the other cards

            {nav_name}._info is manual maintained, its value is {"i18n": {lang: name}}
            {nav_name}.{card_name} is auto generated from card.info,
            "scheduler" is True when the card displays a "Scheduler" group,
            "advanced" is True when the card has nothing in plain sight
        """
        old = read_msgspec(self.nav_index_file)
        out = {}
        for nav_name in self.nav_order_data:
            config = self.dict_nav_config[nav_name]
            # nav name, which must not empty
            empty = True
            for group in config.tasks_data.values():
                if group.displays:
                    empty = False
                    break
            if config.tasks_data and not empty:
                for lang in self.entry.gui_language:
                    key = [nav_name, '_info', 'i18n', lang]
                    value = deep_get(old, key, default='')
                    if not value:
                        value = nav_name
                    deep_set(out, key, value)
            for card_name, data in config.config_data.items():
                # card name
                if card_name.startswith('_'):
                    continue
                try:
                    info = data['_info']
                except KeyError:
                    raise DefinitionError(f'Card "{nav_name}.{card_name}" has no "_info"')
                try:
                    group_name = info['group']
                except KeyError:
                    raise DefinitionError(f'Card "{nav_name}.{card_name}._info" has no "group"')
                try:
                    name = self.dict_group_name_i18n[group_name]
                except KeyError:
                    raise DefinitionError(
                        f'Card "{nav_name}.{card_name}._info" reference a non-exist group: "{group_name}"')
                row = {}
                # a card has scheduler when it displays a group named "Scheduler"
                if any(group == 'Scheduler' for group in data):
                    row['scheduler'] = True
                # the card folds into a bar while its advanced settings are closed
                if _card_is_fully_advanced(data):
                    row['advanced'] = True
                row['i18n'] = name
                deep_set(out, [nav_name, card_name], row)

        return out
