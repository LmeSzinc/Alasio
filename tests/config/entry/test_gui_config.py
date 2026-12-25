"""
Tests of the config view the GUI reads.

The view combines the generated config (rows and their metadata) with the user
settings of one config. A level 1 advanced row also carries the default its
generated config declares: the frontend keeps such a row visible while the
advanced settings of the card are closed, so a change the user made does not
hide in the toggle. A level 2 row never shows a change early and needs no
default, which keeps the payload of the large configs small.
"""
from collections import defaultdict

import pytest

from alasio.config.const import ADVANCED_MODIFIED, ADVANCED_NONE, ADVANCED_TOGGLE
from alasio.config.entry.loader import ModLoader
from alasio.ext import env
from alasio.logger import logger

CARD = 'card-Main-Campaign'
GROUP = 'Campaign'
ADVANCED_ARG = 'AmbushEvade'
PLAIN_ARG = 'Use2xBook'


def nested():
    """A mapping that answers every key with another mapping, like the stub of a user config."""
    return defaultdict(nested)


@pytest.fixture
def loader(monkeypatch):
    """A loader over the real ExampleMod, with the user config stubbed out."""
    # the mod folders resolve against PROJECT_ROOT, which other tests move
    monkeypatch.setattr(env, 'PROJECT_ROOT', env.ALASIO_ROOT)
    return ModLoader(env.ALASIO_ROOT, mod_folders=('ExampleMod',))


@pytest.fixture
def example_mod(loader):
    """The example mod of the repository."""
    try:
        return loader.dict_mod['example_mod']
    except KeyError:
        pytest.skip('example_mod not available')


def nav_view(advanced):
    """
    A one-card view of the main nav whose advanced row carries the given level.

    Args:
        advanced (int): Level of the advanced row, ADVANCED_NONE to leave the
            field out the way the generator does for a plain row

    Returns:
        dict: The view of the nav
    """
    row = {'task': 'Main', 'group': GROUP, 'arg': ADVANCED_ARG, 'dt': 'checkbox', 'value': True}
    if advanced != ADVANCED_NONE:
        row['advanced'] = advanced
    return {
        CARD: {
            '_info': {'group': GROUP, 'arg': '_info', 'card': CARD},
            GROUP: {
                ADVANCED_ARG: row,
                PLAIN_ARG: {'task': 'Main', 'group': GROUP, 'arg': PLAIN_ARG, 'dt': 'checkbox', 'value': False},
            },
        },
    }


def nav_view(advanced, group_advanced=ADVANCED_NONE):
    """
    A one-card view of the main nav whose advanced row carries the given level.

    Args:
        advanced (int): Level of the advanced row, ADVANCED_NONE to leave the
            field out the way the generator does for a plain row
        group_advanced (int): Level of the group meta row, ADVANCED_NONE to
            leave the `_group` row out like a plain group

    Returns:
        dict: The view of the nav
    """
    row = {'task': 'Main', 'group': GROUP, 'arg': ADVANCED_ARG, 'dt': 'checkbox', 'value': True}
    if advanced != ADVANCED_NONE:
        row['advanced'] = advanced
    group = {
        ADVANCED_ARG: row,
        PLAIN_ARG: {'task': 'Main', 'group': GROUP, 'arg': PLAIN_ARG, 'dt': 'checkbox', 'value': False},
    }
    if group_advanced != ADVANCED_NONE:
        group['_group'] = {'group': GROUP, 'advanced': group_advanced}
    return {
        CARD: {
            '_info': {'group': GROUP, 'arg': '_info', 'card': CARD},
            GROUP: group,
        },
    }


def read_view(loader, example_mod, monkeypatch, advanced, group_advanced=ADVANCED_NONE):
    """
    Build the view of one config whose rows carry the given levels.

    Args:
        loader (ModLoader): The loader of the test
        example_mod (Mod): The example mod of the loader
        monkeypatch (MonkeyPatch): The pytest fixture
        advanced (int): Level of the advanced row
        group_advanced (int): Level of the group meta row

    Returns:
        dict: The view of the nav
    """
    config = nested()
    # The user changed the advanced arg away from the default of the generated config
    config['Main'][GROUP][ADVANCED_ARG] = False
    config['Main'][GROUP][PLAIN_ARG] = True
    monkeypatch.setattr(example_mod, 'nav_config_json', lambda file: nav_view(advanced, group_advanced))
    monkeypatch.setattr(example_mod, 'config_read', lambda config_name, ref: config)

    return loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')


def read_row(loader, example_mod, monkeypatch, advanced, group_advanced=ADVANCED_NONE):
    """
    Build the view of one config and return its advanced row.

    Args:
        loader (ModLoader): The loader of the test
        example_mod (Mod): The example mod of the loader
        monkeypatch (MonkeyPatch): The pytest fixture
        advanced (int): Level of the advanced row
        group_advanced (int): Level of the group meta row

    Returns:
        dict: The row of the advanced arg as the GUI receives it
    """
    view = read_view(loader, example_mod, monkeypatch, advanced, group_advanced)
    return view[CARD][GROUP][ADVANCED_ARG]


class TestGetGuiConfigAdvancedDefault:
    """A level 1 advanced row keeps the default of its generated config next to the user value."""

    def test_a_level_1_row_keeps_the_default(self, loader, example_mod, monkeypatch):
        """The row the frontend turns into "shown" still says what a reset restores."""
        row = read_row(loader, example_mod, monkeypatch, ADVANCED_MODIFIED)

        assert row['advanced'] == ADVANCED_MODIFIED
        assert row['value'] is False
        assert row['default'] is True

    def test_a_level_2_row_carries_no_default(self, loader, example_mod, monkeypatch):
        """A level 2 row never shows a change early, so the payload skips its default."""
        row = read_row(loader, example_mod, monkeypatch, ADVANCED_TOGGLE)

        assert row['advanced'] == ADVANCED_TOGGLE
        assert row['value'] is False
        assert 'default' not in row

    def test_a_config_generated_before_the_levels_keeps_the_default_too(self, loader, example_mod, monkeypatch):
        """A stale generated config writes `advanced: true`, which is level 1 as well."""
        row = read_row(loader, example_mod, monkeypatch, True)

        assert row['advanced'] is True
        assert row['default'] is True

    def test_a_plain_row_carries_no_default(self, loader, example_mod, monkeypatch):
        """The default only decides the visibility of a level 1 row."""
        row = read_row(loader, example_mod, monkeypatch, ADVANCED_NONE)

        assert 'advanced' not in row
        assert 'default' not in row


class TestExampleModAdvancedRows:
    """The advanced rows of the shipped example mod are level 1."""

    def test_the_generated_config_carries_the_level(self, loader, example_mod):
        view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')

        row = view[CARD][GROUP][ADVANCED_ARG]
        assert row['advanced'] == ADVANCED_MODIFIED
        # the frontend compares the value with this default
        assert row['default'] is True


class TestGetGuiConfigGroupAdvancedDefault:
    """The level of a group is a floor of the level of its rows."""

    @pytest.mark.parametrize('group_level, arg_level, expected', [
        (ADVANCED_NONE, ADVANCED_MODIFIED, True),
        (ADVANCED_NONE, ADVANCED_TOGGLE, False),
        (ADVANCED_MODIFIED, ADVANCED_NONE, True),
        (ADVANCED_MODIFIED, ADVANCED_MODIFIED, True),
        (ADVANCED_MODIFIED, ADVANCED_TOGGLE, False),
        (ADVANCED_TOGGLE, ADVANCED_NONE, False),
        (ADVANCED_TOGGLE, ADVANCED_MODIFIED, False),
        (ADVANCED_TOGGLE, ADVANCED_TOGGLE, False),
    ], ids=[
        'none-modified', 'none-toggle',
        'modified-none', 'modified-modified', 'modified-toggle',
        'toggle-none', 'toggle-modified', 'toggle-toggle',
    ])
    def test_the_effective_level_decides_the_default(
        self, loader, example_mod, monkeypatch, group_level, arg_level, expected,
    ):
        """Only an effective level 1 row carries its default, max() picks it."""
        row = read_row(loader, example_mod, monkeypatch, arg_level, group_level)

        assert row['value'] is False
        if expected:
            assert row['default'] is True
        else:
            assert 'default' not in row

    def test_every_row_of_a_level_1_group_keeps_its_default(self, loader, example_mod, monkeypatch):
        """The group shows all its rows while one is changed, each compares to its default."""
        view = read_view(loader, example_mod, monkeypatch, ADVANCED_NONE, ADVANCED_MODIFIED)

        group = view[CARD][GROUP]
        assert group[ADVANCED_ARG]['default'] is True
        assert group[ADVANCED_ARG]['value'] is False
        assert group[PLAIN_ARG]['default'] is False
        assert group[PLAIN_ARG]['value'] is True

    def test_a_group_level_written_as_bool_is_level_1(self, loader, example_mod, monkeypatch):
        """A legacy `advanced: true` group keeps the default of its rows too."""
        view = read_view(loader, example_mod, monkeypatch, ADVANCED_NONE, True)

        assert view[CARD][GROUP][PLAIN_ARG]['default'] is False


class TestGetGuiConfigGroupMeta:
    """The group meta row is complete in {nav}_config.json, no i18n is merged into it."""

    def test_group_meta_is_passed_through_unchanged(self, loader, example_mod, monkeypatch):
        """A group has no i18n of its own, the loader leaves the row as generated."""
        with logger.mock_capture_writer() as capture:
            view = read_view(loader, example_mod, monkeypatch, ADVANCED_NONE, ADVANCED_TOGGLE)

        # The group has a {group}._info translation in the nav i18n: it belongs to
        # the card title, it is not a caption of the group block
        assert view[CARD][GROUP]['_group'] == {'group': GROUP, 'advanced': ADVANCED_TOGGLE}
        # The group meta is not an arg: it is skipped by the arg loop, so it
        # asks for no config entry and is never reported as inconsistent
        assert not capture.fd.any_contains('DataInconsistent')

    def test_group_meta_of_a_group_missing_from_i18n(self, loader, example_mod, monkeypatch):
        """A group the nav i18n knows nothing about is passed through the same way."""
        view_data = {
            CARD: {
                '_info': {'group': GROUP, 'arg': '_info', 'card': CARD},
                'Missing': {
                    '_group': {'group': 'Missing', 'advanced': ADVANCED_TOGGLE},
                    PLAIN_ARG: {'task': 'Main', 'group': 'Missing', 'arg': PLAIN_ARG,
                                'dt': 'checkbox', 'value': False},
                },
            },
        }
        monkeypatch.setattr(example_mod, 'nav_config_json', lambda file: view_data)
        monkeypatch.setattr(example_mod, 'config_read', lambda config_name, ref: nested())
        view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')

        assert view[CARD]['Missing']['_group'] == {'group': 'Missing', 'advanced': ADVANCED_TOGGLE}
