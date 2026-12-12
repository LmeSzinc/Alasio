import pytest

import alasio.config_dev.migrate.discover as discover
from alasio.config_dev.migrate.discover import VersionStep, discover_versions
from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]


@pytest.fixture
def folder(fs):
    """The migration folder of a mod, on the root of the fake filesystem."""
    return str(PathStr.new(fs.root_dir.path).joinpath('mod/module/config/_migrate'))


def version_file(folder, version):
    return f'{folder}/v{version}.py'


def write_version(fs, folder, version, content=''):
    fs.create_file(version_file(folder, version), contents=content)


class TestFolder:
    """
    A missing folder, a path that is not a folder and an empty folder are version 0.
    """

    def test_missing_folder(self, fs, folder):
        assert discover_versions(folder) == (0, ())

    def test_empty_folder(self, fs, folder):
        fs.create_dir(folder)
        assert discover_versions(folder) == (0, ())

    def test_path_is_a_file(self, fs, folder):
        fs.create_file(folder, contents='')
        assert discover_versions(folder) == (0, ())


class TestChain:
    """
    The chain is the version files from `v1.py` to the highest number.
    """

    def test_single_version(self, fs, folder):
        write_version(fs, folder, 1)
        target, steps = discover_versions(folder)
        assert target == 1
        assert steps == (VersionStep(1, version_file(folder, 1)),)
        assert isinstance(steps[0], VersionStep)

    def test_chain_is_ordered_by_version(self, fs, folder):
        # created out of order, the chain is still v1 -> v2 -> v3
        for version in (3, 1, 2):
            write_version(fs, folder, version)
        target, steps = discover_versions(folder)
        assert target == 3
        assert [step.version for step in steps] == [1, 2, 3]
        assert [step.file for step in steps] == [version_file(folder, version) for version in (1, 2, 3)]

    def test_hundred_versions(self, fs, folder):
        for version in range(1, 101):
            write_version(fs, folder, version)
        target, steps = discover_versions(folder)
        assert target == 100
        assert len(steps) == 100
        assert steps[-1] == VersionStep(100, version_file(folder, 100))

    def test_file_content_is_never_read(self, fs, folder):
        # not valid utf-8 and not python: discovering a version must not read it
        fs.create_file(version_file(folder, 1), contents=b'\xff\xfe not python')
        assert discover_versions(folder) == (1, (VersionStep(1, version_file(folder, 1)),))

    def test_windows_separators(self, folder, monkeypatch):
        """
        `iter_files()` yields the separator of the OS, the step keeps a posix
        path like the rest of the generated files.
        """
        monkeypatch.setattr(
            discover, 'iter_files', lambda root, ext='': iter([f'{folder}\\v1.py']))
        assert discover_versions(folder) == (1, (VersionStep(1, f'{folder}/v1.py'),))


class TestBrokenChain:
    """
    A hole in the chain is rejected, before a broken chain can ship.
    """

    @pytest.mark.parametrize('versions, missing', [
        ((1, 3), '"v2.py"'),
        ((3,), '"v1.py", "v2.py"'),
    ])
    def test_chain_with_a_hole_is_rejected(self, fs, folder, versions, missing):
        for version in versions:
            write_version(fs, folder, version)
        with pytest.raises(DefinitionError) as excinfo:
            discover_versions(folder)
        error = excinfo.value
        assert error.msg == (
            f'Config migration chain is broken: missing {missing} for target version 3')
        assert error.file == folder


class TestOtherFiles:
    """
    Only `v{i}.py` is a version file, every other file is treated as not there.
    """

    @pytest.mark.parametrize('name', [
        'v0.py', 'v01.py', 'V2.py', 'v2.txt', 'v1.py.bak', 'helpers.py', '__init__.py',
    ])
    def test_other_files_are_not_version_files(self, fs, folder, name):
        fs.create_file(f'{folder}/{name}', contents='')
        assert discover_versions(folder) == (0, ())

    def test_version_zero_does_not_start_the_chain(self, fs, folder):
        fs.create_file(f'{folder}/v0.py', contents='')
        write_version(fs, folder, 1)
        target, steps = discover_versions(folder)
        assert target == 1
        assert [step.version for step in steps] == [1]

    def test_a_folder_named_as_a_version_is_not_a_version_file(self, fs, folder):
        write_version(fs, folder, 1)
        fs.create_dir(version_file(folder, 2))
        target, steps = discover_versions(folder)
        assert target == 1
        assert [step.version for step in steps] == [1]
