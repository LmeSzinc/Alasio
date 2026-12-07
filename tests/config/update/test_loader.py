import pytest

from alasio.config.entry.mod_base import ModBase
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.config.entry.model import UpdateFileRef, UpdateFuncRef
from alasio.config.update.loader import iter_update_funcs, iter_updates
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401


@pytest.fixture
def path_config(fs):
    """The config folder of a mod, on the root of the fake filesystem."""
    return str(PathStr.new(fs.root_dir.path).joinpath('mod/module/config'))


def version_source(version):
    return f"""\
def update_row(Main_Emotion: dict) -> None:
    Main_Emotion['Version'] = {version}
"""


def write_version(fs, path_config, version, content=None):
    """
    Create an update file of the fake filesystem.
    """
    if content is None:
        content = version_source(version)
    fs.create_file(f'{path_config}/_update/v{version}.py', contents=content)


def file_ref(version, name='update_row', args=None):
    """
    The index entry of a version file created by write_version().
    """
    if args is None:
        args = {'Main_Emotion': ('Main', 'Emotion')}
    return UpdateFileRef(
        file=f'_update/v{version}.py',
        func=[UpdateFuncRef(name=name, args=args)],
    )


def index_of(*versions):
    """
    An update index of the given versions, the keys are json object keys.
    """
    return {str(version): file_ref(version) for version in versions}


class TestIterUpdates:
    """
    The chain is the index, the versions run in version order after `applied`.
    """

    def test_loads_in_order(self, fs, path_config):
        write_version(fs, path_config, 1)
        write_version(fs, path_config, 2)
        with fs.patch_open_code():
            updates = [
                (version, ref)
                for version, ref, _ in iter_updates(path_config, index_of(1, 2), 0)
            ]
        assert updates == [(1, file_ref(1)), (2, file_ref(2))]

    def test_index_order_is_ignored(self, fs, path_config):
        for version in (1, 2, 3):
            write_version(fs, path_config, version)
        # a json object keeps its order, the chain is sorted by version
        index = {'3': file_ref(3), '1': file_ref(1), '2': file_ref(2)}
        with fs.patch_open_code():
            versions = [version for version, _, _ in iter_updates(path_config, index, 0)]
        assert versions == [1, 2, 3]

    def test_starts_after_the_applied_version(self, fs, path_config):
        for version in (1, 2, 3):
            write_version(fs, path_config, version)
        with fs.patch_open_code():
            versions = [
                version for version, _, _ in iter_updates(path_config, index_of(1, 2, 3), 1)
            ]
        assert versions == [2, 3]

    def test_nothing_to_do(self, fs, path_config):
        write_version(fs, path_config, 1)
        with fs.patch_open_code():
            assert list(iter_updates(path_config, index_of(1), 1)) == []

    def test_no_index(self, fs, path_config):
        with fs.patch_open_code():
            assert list(iter_updates(path_config, {}, 0)) == []

    def test_a_missing_file_is_skipped(self, fs, path_config):
        # the index lists v2, the file is gone: v3 still repairs the config
        write_version(fs, path_config, 1)
        write_version(fs, path_config, 3)
        with fs.patch_open_code():
            with logger.mock_capture_writer() as capture:
                versions = [
                    version for version, _, _ in iter_updates(path_config, index_of(1, 2, 3), 0)
                ]
        assert versions == [1, 3]
        assert capture.fd.any_contains('Config update v2 is skipped, cannot load "_update/v2.py"')

    def test_a_broken_file_is_skipped_and_reported(self, fs, path_config):
        write_version(fs, path_config, 1, content='import a_package_that_does_not_exist\n')
        write_version(fs, path_config, 2)
        with fs.patch_open_code():
            with logger.mock_capture_writer() as capture:
                versions = [version for version, _, _ in iter_updates(path_config, index_of(1, 2), 0)]
        assert versions == [2]
        assert capture.fd.any_contains('Config update v1 is skipped')

    def test_a_directory_named_as_a_version_is_skipped(self, fs, path_config):
        write_version(fs, path_config, 1)
        fs.create_dir(f'{path_config}/_update/v2.py')
        with fs.patch_open_code():
            with logger.mock_capture_writer() as capture:
                versions = [
                    version for version, _, _ in iter_updates(path_config, index_of(1, 2), 0)
                ]
        assert versions == [1]
        assert capture.fd.any_contains('Config update v2 is skipped')

    def test_a_version_not_in_the_index_does_not_run(self, fs, path_config):
        # the file is there, the index does not list it: the index is the chain
        write_version(fs, path_config, 1)
        write_version(fs, path_config, 2)
        with fs.patch_open_code():
            versions = [version for version, _, _ in iter_updates(path_config, index_of(2), 0)]
        assert versions == [2]

    def test_the_folder_around_the_indexed_files_is_not_read(self, fs, path_config):
        # an update file outside the index is never looked at, even a broken one
        write_version(fs, path_config, 1)
        fs.create_file(
            f'{path_config}/_update/v2.py',
            contents='raise ValueError("this file is not in the index")\n')
        with fs.patch_open_code():
            versions = [version for version, _, _ in iter_updates(path_config, index_of(1), 0)]
        assert versions == [1]

    def test_the_file_path_comes_from_the_index(self, fs, path_config):
        fs.create_file(
            f'{path_config}/_update/rename.py',
            contents="def update_row(Main_Emotion: dict) -> None:\n    pass\n")
        index = {'1': UpdateFileRef(
            file='_update/rename.py', func=[UpdateFuncRef(name='update_row', args={})])}
        with fs.patch_open_code():
            _version, ref, _module = next(iter_updates(path_config, index, 0))
        assert ref.file == '_update/rename.py'


class TestIterUpdateFuncs:
    """
    The functions of a loaded file are resolved by the names of the index.
    """

    def test_resolves_by_index_name(self, fs, path_config):
        write_version(fs, path_config, 1)
        with fs.patch_open_code():
            _version, ref, module = next(iter_updates(path_config, index_of(1), 0))
            funcs = list(iter_update_funcs(module, ref))
        assert [func_ref.name for func_ref, _ in funcs] == ['update_row']
        row = {}
        funcs[0][1](Main_Emotion=row)
        assert row == {'Version': 1}

    def test_a_missing_function_raises(self, fs, path_config):
        write_version(fs, path_config, 1)
        index = {'1': file_ref(1, name='update_missing')}
        with fs.patch_open_code():
            _version, ref, module = next(iter_updates(path_config, index, 0))
            with pytest.raises(ImportError) as excinfo:
                list(iter_update_funcs(module, ref))
        assert str(excinfo.value) == 'Update file "_update/v1.py" does not define "update_missing"'

    def test_no_function(self, fs, path_config):
        write_version(fs, path_config, 1)
        index = {'1': UpdateFileRef(file='_update/v1.py', func=[])}
        with fs.patch_open_code():
            _version, ref, module = next(iter_updates(path_config, index, 0))
            assert list(iter_update_funcs(module, ref)) == []


class TestUpdateIndexData:
    """
    ModBase reads update.index.json into the structs of the runtime.
    """

    def test_reads_the_index(self, fs):
        root = PathStr.new(fs.root_dir.path).joinpath('mod')
        mod = ModBase(ModEntry(root=root, data=ModEntryModel.build(name='test_mod')))
        fs.create_file(
            str(mod.path_config.joinpath('_index/update.index.json')),
            contents='{"1": {"file": "_update/v1.py", "func": '
                     '[{"name": "update_emotion", "args": {"emotion": ["Main", "Emotion"]}}]}}')
        index = mod.update_index_data()
        assert list(index) == ['1']
        assert index['1'].file == '_update/v1.py'
        assert index['1'].func[0].name == 'update_emotion'
        assert index['1'].func[0].args == {'emotion': ('Main', 'Emotion')}

    def test_no_index(self, fs):
        # a path of its own, the json cache is keyed by path and outlives a test
        root = PathStr.new(fs.root_dir.path).joinpath('mod_without_index')
        mod = ModBase(ModEntry(root=root, data=ModEntryModel.build(name='test_mod')))
        with logger.mock_capture_writer():
            assert mod.update_index_data() == {}
