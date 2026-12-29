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
    # the backend serves the view: every model file is executed on its own,
    # not imported through the package of the mod
    monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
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


def read_row(loader, example_mod, monkeypatch, advanced):
    """
    Build the view of one config whose advanced row carries the given level.

    Args:
        loader (ModLoader): The loader of the test
        example_mod (Mod): The example mod of the loader
        monkeypatch (MonkeyPatch): The pytest fixture
        advanced (int): Level of the advanced row

    Returns:
        dict: The row of the advanced arg as the GUI receives it
    """
    config = nested()
    # The user changed the advanced arg away from the default of the generated config
    config['Main'][GROUP][ADVANCED_ARG] = False
    config['Main'][GROUP][PLAIN_ARG] = True
    monkeypatch.setattr(example_mod, 'nav_config_json', lambda file: nav_view(advanced))
    monkeypatch.setattr(example_mod, 'config_read', lambda config_name, ref: config)

    view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')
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


class TestViewNavIdentity:
    """
    The view names the nav it belongs to.

    The ConfigArg topic keeps the previous snapshot while a nav switch is in
    flight, so the frontend has to know which nav a snapshot describes before it
    lets the snapshot drive anything: card keys repeat across navs.
    """

    def test_the_view_names_its_nav(self, loader, example_mod):
        view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')

        assert view['_info'] == {'nav': 'main'}

    def test_the_identity_adds_no_card(self, loader, example_mod):
        """The metadata key is not a card: every other key holds a card of the nav."""
        view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')
        nav_ref = example_mod.config_index_data()['main']
        generated = example_mod.nav_config_json(nav_ref.file)

        assert list(view['_info']) == ['nav']
        assert set(view) == set(generated) | {'_info'}

    def test_a_dashboard_view_names_the_dashboard_nav(self, loader, example_mod):
        """The Dashboard topic shares the builder with nav fixed to 'dashboard'."""
        view = loader.get_gui_config('example_mod', ':memory:', 'dashboard', 'en-US')

        assert view['_info'] == {'nav': 'dashboard'}

    def test_an_unknown_nav_answers_no_view(self, loader, example_mod):
        """Nothing to name when the nav does not exist."""
        assert loader.get_gui_config('example_mod', ':memory:', 'no_such_nav', 'en-US') == {}

    def test_an_unknown_mod_answers_no_view(self, loader, example_mod):
        assert loader.get_gui_config('no_such_mod', ':memory:', 'main', 'en-US') == {}
