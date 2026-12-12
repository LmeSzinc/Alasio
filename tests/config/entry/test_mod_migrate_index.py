"""
Tests of the migration index reader of a mod, ModBase.migrate_index_data().

The chain of a mod is ``_index/migrate.index.json``. A mod that ships no
migration has no file at all: the generation removes the index of an empty
chain, and alasio ships no chain most of the time. The reader therefore answers
an empty chain without a report for a file that is not there, while a file that
is there but cannot be decoded is reported: the two states are not the same.
"""
import json
import uuid

import pytest

from alasio.config.entry.mod_base import ModBase
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.config.entry.model import JSON_PACK_CACHE
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

CHAIN = {
    '1': {
        'file': '_migrate/v1.py',
        'func': [{'name': 'migrate_mode', 'args': {'Main_Emotion': ['Main', 'Emotion']}}],
    },
}


def make_mod(fs):
    """
    Build a mod on the fake filesystem, in a folder of its own.

    Args:
        fs (FakeFilesystem): The in-memory filesystem fixture

    Returns:
        ModBase: The mod, its index folder created
    """
    root = PathStr.new(fs.root_dir.path).joinpath(f'mod_{uuid.uuid4().hex[:8]}')
    fs.create_dir(root.joinpath('module/config/_index'))
    return ModBase(ModEntry(root=root, data=ModEntryModel.build(name='test_mod')))


def index_file(mod):
    """
    Path of migrate.index.json of a mod.

    Returns:
        PathStr:
    """
    return mod.path_config.joinpath('_index/migrate.index.json')


class TestMigrateIndex:
    def test_a_shipped_chain_is_decoded(self, fs):
        mod = make_mod(fs)
        fs.create_file(index_file(mod), contents=json.dumps(CHAIN))

        index = mod.migrate_index_data()

        assert list(index) == ['1']
        assert index['1'].file == '_migrate/v1.py'
        assert index['1'].func[0].name == 'migrate_mode'
        assert index['1'].func[0].args == {'Main_Emotion': ('Main', 'Emotion')}

    def test_a_missing_index_is_no_chain_and_no_report(self, fs):
        """A release without a migration has no index, which is a normal state"""
        mod = make_mod(fs)

        with logger.mock_capture_writer() as capture:
            index = mod.migrate_index_data()

        assert index == {}
        assert capture.concat() == ''

    def test_an_index_that_cannot_be_decoded_is_reported(self, fs):
        """A file that is there but broken is not a release without a chain"""
        mod = make_mod(fs)
        file = index_file(mod)
        fs.create_file(file, contents='{not json')

        with logger.mock_capture_writer() as capture:
            index = mod.migrate_index_data()

        assert index == {}
        assert capture.concat() == f"""\
ERROR | Failed to read model json: "{file}": JSON is malformed: object keys must be strings (byte 1)
"""

    def test_the_index_is_read_once(self, fs, monkeypatch):
        """The chain of a mod does not change in a process, the read is cached"""
        mod = make_mod(fs)
        fs.create_file(index_file(mod), contents=json.dumps(CHAIN))
        reads = []
        original = JSON_PACK_CACHE.load_resource

        def spy(path):
            reads.append(path)
            return original(path)

        monkeypatch.setattr(JSON_PACK_CACHE, 'load_resource', spy)

        mod.migrate_index_data()
        mod.migrate_index_data()

        assert reads == [str(index_file(mod))]
