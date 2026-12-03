"""
Tests of the config view the GUI reads.

The view combines the generated config (rows and their metadata) with the user
settings of one config. An advanced row also carries the default its generated
config declares: the frontend keeps a row the user changed visible while the
advanced settings of the card are closed, so the change does not hide in the
toggle.
"""
from collections import defaultdict

import pytest

from alasio.config.entry.loader import ModLoader
from alasio.ext import env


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


class TestGetGuiConfigAdvancedDefault:
    """An advanced row keeps the default of its generated config next to the user value."""

    def test_advanced_row_keeps_the_default_of_the_generated_config(self, loader, example_mod, monkeypatch):
        """A changed advanced row still carries the value a reset would restore."""
        config = nested()
        config['Main']['Campaign']['AmbushEvade'] = False
        monkeypatch.setattr(example_mod, 'config_read', lambda config_name, ref: config)

        view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')

        row = view['card-Main-Campaign']['Campaign']['AmbushEvade']
        assert row['advanced'] is True
        assert row['value'] is False
        assert row['default'] is True

    def test_plain_row_carries_no_default(self, loader, example_mod, monkeypatch):
        """The default is only needed to decide the visibility of an advanced row."""
        monkeypatch.setattr(example_mod, 'config_read', lambda config_name, ref: nested())

        view = loader.get_gui_config('example_mod', ':memory:', 'main', 'en-US')

        row = view['card-Main-Campaign']['Campaign']['Use2xBook']
        assert 'default' not in row
