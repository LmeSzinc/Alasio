"""
Tests of the requests ScanTable.config_add() and config_copy() refuse, and of a copy.

A config is a database file under the project root, and a request that cannot
create one is refused before sqlite opens it: the name is empty, invalid or
reserved, the file is already there, the file to copy is not. Those branches
answer the request on their own, so the project root of these tests is the
in-memory filesystem and the file of a copy is bytes.

The request that writes the file, and the version record a created config
carries, need a real database: sqlite writes through its own library, which the
in-memory filesystem does not cover, and a config name of ':memory:' is refused.
Those tests are in test_config_add_real.py, which runs on CI only.
"""
from types import SimpleNamespace

import pytest

from alasio.backend.reactive.event import RpcValueError
from alasio.config.table.scan import ScanTable
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

CONFIG_NAME = 'test_config'
COPY_NAME = f'{CONFIG_NAME}_copy'
MOD_NAME = 'example_mod'
# The first bytes of every sqlite file, what a copy hands on unchanged
DB_HEADER = b'SQLite format 3\x00'


@pytest.fixture(autouse=True)
def project_root(fs, monkeypatch):
    """
    Point the project root at the root of the in-memory filesystem, so a config
    path is a path of the fake filesystem.

    The scan table is a singleton that holds the root it was created with, so it
    is dropped around every test.
    """
    root = PathStr.new(fs.root_dir.path)
    fs.create_dir(root.joinpath('config'))
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)
    ScanTable.singleton_clear()
    yield
    ScanTable.singleton_clear()


def make_mod(version=3, alasio_version=2):
    """
    A mod of the shape the table reads: its name and the versions it declares.

    Returns:
        SimpleNamespace: name and the two config versions
    """
    return SimpleNamespace(name=MOD_NAME, config_version=version, alasio_config_version=alasio_version)


def config_file(name):
    """
    Path of the file of a config, the way the table derives it.

    Args:
        name (str): Config name

    Returns:
        PathStr:
    """
    return env.PROJECT_ROOT.joinpath(f'config/{name}.db')


class TestNameCheck:
    """
    A name that cannot be a config is refused before anything is read or written.
    """

    @pytest.mark.parametrize('name, message', [
        ('', 'Filename cannot be empty'),
        ('a/b', 'Filename should not contain character: "/"'),
        (':memory:', 'Filename should not contain character: ":"'),
        ('gui', 'Config name is protected: "gui"'),
        ('webapp', 'Config name is protected: "webapp"'),
        ('template', 'Config name is protected: "template"'),
        ('Template_dev', 'Config name is protected: "Template_dev"'),
    ])
    def test_config_add_refuses_the_name(self, name, message):
        with pytest.raises(RpcValueError) as excinfo:
            ScanTable().config_add(name, make_mod())
        assert str(excinfo.value) == message

    @pytest.mark.parametrize('source, target, message', [
        ('', COPY_NAME, 'Filename cannot be empty'),
        (CONFIG_NAME, '', 'Filename cannot be empty'),
        ('gui', COPY_NAME, 'Config name is protected: "gui"'),
        (CONFIG_NAME, ':memory:', 'Filename should not contain character: ":"'),
    ])
    def test_config_copy_refuses_the_name(self, source, target, message):
        with pytest.raises(RpcValueError) as excinfo:
            ScanTable().config_copy(source, target)
        assert str(excinfo.value) == message


class TestAdd:
    def test_an_existing_config_file_is_refused(self, fs):
        """The file decides, and a refused request leaves it as it was"""
        file = config_file(CONFIG_NAME)
        fs.create_file(file, contents=DB_HEADER)

        with pytest.raises(RpcValueError) as excinfo:
            ScanTable().config_add(CONFIG_NAME, make_mod())

        assert str(excinfo.value) == f'Config file to add already exists {file}'
        with open(file, 'rb') as f:
            assert f.read() == DB_HEADER


class TestCopy:
    def test_a_copy_of_a_missing_config_is_refused(self):
        with pytest.raises(RpcValueError) as excinfo:
            ScanTable().config_copy(CONFIG_NAME, COPY_NAME)
        assert str(excinfo.value) == f'Source file to copy not found: {config_file(CONFIG_NAME)}'

    def test_a_copy_onto_an_existing_file_is_refused(self, fs):
        fs.create_file(config_file(CONFIG_NAME), contents=DB_HEADER)
        fs.create_file(config_file(COPY_NAME), contents=DB_HEADER)

        with pytest.raises(RpcValueError) as excinfo:
            ScanTable().config_copy(CONFIG_NAME, COPY_NAME)

        assert str(excinfo.value) == f'Target file to copy already exists: {config_file(COPY_NAME)}'

    def test_a_copy_onto_itself_is_refused(self):
        with pytest.raises(RpcValueError) as excinfo:
            ScanTable().config_copy(CONFIG_NAME, CONFIG_NAME)
        assert str(excinfo.value) == f'Target is the same as source: "{CONFIG_NAME}"'

    def test_a_copied_file_holds_the_bytes_of_the_source(self, fs):
        source = config_file(CONFIG_NAME)
        target = config_file(COPY_NAME)
        content = DB_HEADER + b'\x00' * 16
        fs.create_file(source, contents=content)

        with logger.mock_capture_writer() as capture:
            ScanTable().config_copy(CONFIG_NAME, COPY_NAME)

        assert capture.concat() == f"""\
INFO | config_copy: source="{CONFIG_NAME}", target="{COPY_NAME}"
"""
        with open(target, 'rb') as f:
            assert f.read() == content
