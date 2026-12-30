"""
Tests for the trees of the cleanup (alasio/deploy_dev/cleanup/path.py):

- ``TreeRoot``, the install tree of a wheel a pack is built from;
- ``FolderRoot``, a folder of the file system and its dry run plan;
- ``installed_distributions()``, the distributions a site-packages holds.
"""
import os

import pytest

from alasio.deploy_dev.cleanup.path import CleanupPath, FolderRoot, TreeRoot, installed_distributions
from alasio.ext.path.calc import joinpath
from alasio.testing.filesystem import fs  # noqa: F401


@pytest.fixture
def site(fs):
    """
    Folder of the tests, below the root of the fake filesystem.

    The paths the file system answers carry the root, so a rule that joins the
    root has to be given the same absolute path.

    Args:
        fs (FakeFilesystem): Active fake filesystem

    Returns:
        str: Path of the folder
    """
    # joinpath() keeps the POSIX root "/" as it is, an f-string would build
    # "//site" out of the root and the name
    folder = joinpath(fs.root_dir.path, 'site')
    fs.create_dir(folder)
    return folder


def make_tree(files):
    """
    Build the install tree a pack is built from.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


class TestTreeRoot:
    """The install tree of a wheel is the tree of the cleanup."""

    def test_remove_folder_drops_every_file_below(self):
        tree = make_tree([
            'pkg/__init__.py',
            'pkg/tests/__init__.py',
            'pkg/tests/test_a.py',
            'pkg/tests/data/table.txt',
            'pkg/testing/__init__.py',
        ])
        root = TreeRoot(tree)
        assert (root.path / 'pkg/tests').folder_rmtree()
        assert sorted(tree) == ['pkg/__init__.py', 'pkg/testing/__init__.py']
        assert sorted(root.removed) == [
            'pkg/tests/__init__.py',
            'pkg/tests/data/table.txt',
            'pkg/tests/test_a.py',
        ]

    def test_remove_missing_folder_is_a_noop(self):
        tree = make_tree(['pkg/__init__.py'])
        root = TreeRoot(tree)
        assert not (root.path / 'other/tests').folder_rmtree()
        assert root.removed == []
        assert tree == make_tree(['pkg/__init__.py'])

    def test_folder_removal_does_not_take_a_lookalike(self):
        """A folder is removed by its path, not by its name prefix."""
        tree = make_tree(['pkg/tests/__init__.py', 'pkg/tests_helper.py', 'pkg/testing.py'])
        root = TreeRoot(tree)
        (root.path / 'pkg/tests').folder_rmtree()
        assert sorted(tree) == ['pkg/testing.py', 'pkg/tests_helper.py']

    def test_remove_file(self):
        tree = make_tree(['pkg/__init__.py', 'pkg/tests.py'])
        root = TreeRoot(tree)
        assert (root.path / 'pkg/tests.py').file_remove()
        assert sorted(tree) == ['pkg/__init__.py']
        assert root.removed == ['pkg/tests.py']
        # a second removal of the same path is a no-op
        assert not (root.path / 'pkg/tests.py').file_remove()
        assert root.removed == ['pkg/tests.py']

    def test_exists(self):
        """A path is a file of the tree, a folder that holds one, or the root."""
        root = TreeRoot(make_tree(['pkg/tests/test_a.py']))
        assert root.path.exists()
        assert (root.path / 'pkg').exists()
        assert (root.path / 'pkg/tests').exists()
        assert (root.path / 'pkg/tests/test_a.py').exists()
        assert not (root.path / 'pkg/testing').exists()
        assert not (root.path / 'other').exists()

    def test_iter_files(self):
        tree = make_tree([
            'pkg/__init__.py',
            'pkg/tests/test_a.py',
            'pkg/tests/data/table.txt',
        ])
        root = TreeRoot(tree)
        folder = root.path / 'pkg/tests'
        # the default is the direct files of the folder only
        assert [str(path) for path in folder.iter_files()] == ['pkg/tests/test_a.py']
        assert sorted(str(path) for path in folder.iter_files(recursive=True)) == [
            'pkg/tests/data/table.txt',
            'pkg/tests/test_a.py',
        ]
        assert [str(path) for path in folder.iter_files(ext='.txt', recursive=True)] == [
            'pkg/tests/data/table.txt',
        ]
        # the root iterates the whole tree
        assert len(root.path.iter_files(recursive=True)) == len(tree)

    def test_iter_folders(self):
        tree = make_tree([
            'pkg/__init__.py',
            'pkg/tests/data/table.txt',
            'other/__init__.py',
        ])
        root = TreeRoot(tree)
        assert [str(path) for path in (root.path / 'pkg').iter_folders()] == ['pkg/tests']
        # a folder before its subfolders
        assert [str(path) for path in (root.path / 'pkg').iter_folders(recursive=True)] == [
            'pkg/tests',
            'pkg/tests/data',
        ]
        assert not (root.path / 'other').iter_folders()

    def test_iter_files_of_a_folder_only(self):
        tree = make_tree(['pkg/a.py', 'pkg/sub/b.py', 'other/c.py'])
        root = TreeRoot(tree)
        # the direct files of the folder only
        assert [str(path) for path in (root.path / 'pkg').iter_files()] == ['pkg/a.py']
        assert [str(path) for path in (root.path / 'pkg').iter_files(recursive=True)] == [
            'pkg/a.py', 'pkg/sub/b.py',
        ]
        # the extension filter of the whole tree
        assert [str(path) for path in root.path.iter_files(ext='.py', recursive=True)] == [
            'pkg/a.py', 'pkg/sub/b.py', 'other/c.py',
        ]

    def test_iter_folders_of_a_nested_tree(self):
        """The folders are collected from the keys whatever their order."""
        tree = make_tree([
            'pkg/deep/er/file.py',
            'pkg/other.py',
            'pkg/deep/file.py',
            'top/file.py',
        ])
        root = TreeRoot(tree)
        assert [str(path) for path in (root.path / 'pkg').iter_folders()] == ['pkg/deep']
        assert [str(path) for path in (root.path / 'pkg').iter_folders(recursive=True)] == [
            'pkg/deep', 'pkg/deep/er',
        ]
        # a folder before its subfolders, the whole tree
        assert [str(path) for path in root.path.iter_folders(recursive=True)] == [
            'pkg', 'pkg/deep', 'pkg/deep/er', 'top',
        ]

    def test_iter_files_is_a_list(self):
        """A rule removes the files it iterates: the iteration is materialized."""
        tree = make_tree(['pkg/README.rst', 'pkg/__init__.py'])
        root = TreeRoot(tree)
        for file in root.path.iter_files(recursive=True):
            file.file_remove()
        assert tree == {}

    def test_must_exist_of_a_missing_file(self):
        root = TreeRoot(make_tree(['pkg/__init__.py']))
        (root.path / 'pkg/runtime.py').must_exist()
        assert root.missing == ['pkg/runtime.py']

    def test_must_exist_of_a_removed_file(self):
        root = TreeRoot(make_tree(['pkg/runtime.py']))
        (root.path / 'pkg/runtime.py').file_remove()
        (root.path / 'pkg/runtime.py').must_exist()
        assert root.missing == ['pkg/runtime.py']

    def test_must_exist_of_a_present_file(self):
        root = TreeRoot(make_tree(['pkg/runtime.py']))
        (root.path / 'pkg/runtime.py').must_exist()
        assert root.missing == []

    def test_installed_mapping(self):
        root = TreeRoot({}, name='Ruamel.YAML', version='0.18.6')
        assert root.installed == {'ruamel-yaml': '0.18.6'}

    def test_installed_is_empty_without_a_name(self):
        assert TreeRoot({}).installed == {}


class TestFolderRoot:
    """A folder of the file system is the tree of the cleanup."""

    def test_remove_folder(self, fs, site, capsys):
        fs.create_file(f'{site}/pkg/__init__.py', contents=b'')
        fs.create_file(f'{site}/pkg/tests/test_a.py', contents=b'')
        root = FolderRoot(site)
        assert (root.path / 'pkg/tests').folder_rmtree()
        assert not os.path.exists(f'{site}/pkg/tests')
        assert os.path.exists(f'{site}/pkg/__init__.py')
        assert root.removed == [f'{site}/pkg/tests']
        # the log of the build is the record of the removals
        assert capsys.readouterr().out == f'rmtree {site}/pkg/tests\n'

    def test_remove_file(self, fs, site, capsys):
        fs.create_file(f'{site}/pkg/tests.py', contents=b'')
        root = FolderRoot(site)
        assert (root.path / 'pkg/tests.py').file_remove()
        assert not os.path.exists(f'{site}/pkg/tests.py')
        assert capsys.readouterr().out == f'remove {site}/pkg/tests.py\n'

    def test_missing_folder_is_a_noop(self, site, capsys):
        root = FolderRoot(site)
        assert not (root.path / 'pkg/tests').folder_rmtree()
        assert not (root.path / 'pkg/tests.py').file_remove()
        assert root.removed == []
        assert capsys.readouterr().out == ''

    def test_iter_files_and_folders(self, fs, site):
        fs.create_file(f'{site}/pkg/__init__.py', contents=b'')
        fs.create_file(f'{site}/pkg/tests/test_a.py', contents=b'')
        root = FolderRoot(site)
        folder = root.path / 'pkg'
        assert [str(path) for path in folder.iter_files()] == [f'{site}/pkg/__init__.py']
        assert sorted(str(path) for path in folder.iter_files(recursive=True)) == [
            f'{site}/pkg/__init__.py',
            f'{site}/pkg/tests/test_a.py',
        ]
        assert [str(path) for path in folder.iter_folders()] == [f'{site}/pkg/tests']

    def test_must_exist(self, site):
        root = FolderRoot(site)
        (root.path / 'os.py').must_exist()
        assert root.missing == [f'{site}/os.py']

    def test_dry_run_removes_nothing(self, fs, site, capsys):
        """A plan reports the removals and leaves every file of the folder."""
        fs.create_file(f'{site}/pkg/tests/test_a.py', contents=b'')
        fs.create_file(f'{site}/pkg/runtime.py', contents=b'')
        root = FolderRoot(site, dry_run=True)
        assert (root.path / 'pkg/tests').folder_rmtree()
        assert (root.path / 'pkg/runtime.py').file_remove()
        assert not (root.path / 'pkg/__init__.py').file_remove()
        assert os.path.exists(f'{site}/pkg/tests/test_a.py')
        assert os.path.exists(f'{site}/pkg/runtime.py')
        assert root.removed == [f'{site}/pkg/tests', f'{site}/pkg/runtime.py']
        assert capsys.readouterr().out == (
            f'rmtree {site}/pkg/tests\nremove {site}/pkg/runtime.py\n')

    def test_installed_of_the_folder(self, fs, site):
        fs.create_file(f'{site}/pkg-1.0.dist-info/METADATA', contents=b'')
        root = FolderRoot(site)
        assert root.installed == {'pkg': '1.0'}

    def test_installed_is_read_once(self, fs, site):
        root = FolderRoot(site)
        assert root.installed == {}
        fs.create_file(f'{site}/pkg-1.0.dist-info/METADATA', contents=b'')
        assert root.installed == {}


class TestInstalledDistributions:
    """The metadata entries name the distributions a folder holds."""

    def test_dist_info(self, fs, site):
        for entry in (
            'numpy-2.1.0.dist-info',
            'opencv_python-4.10.0.84.dist-info',
            'zope_interface-7.2.dist-info',
            'ruamel.yaml-0.18.6.dist-info',
        ):
            fs.create_dir(f'{site}/{entry}')
        fs.create_dir(f'{site}/h11')
        assert installed_distributions(site) == {
            'numpy': '2.1.0',
            'opencv-python': '4.10.0.84',
            'zope-interface': '7.2',
            'ruamel-yaml': '0.18.6',
        }

    def test_egg_info(self, fs, site):
        """A legacy setuptools installation names its version and python tag."""
        fs.create_dir(f'{site}/zope.interface-7.2-py3.11.egg-info')
        fs.create_file(f'{site}/pywin32.egg-info', contents=b'')
        assert installed_distributions(site) == {
            'zope-interface': '7.2',
            'pywin32': '',
        }

    def test_missing_folder(self):
        assert installed_distributions('/missing') == {}


class TestCleanupPath:
    """A path of a cleanup stays a PathStr of its root."""

    def test_join_keeps_the_root(self):
        root = TreeRoot({})
        path = root.path / 'pkg/tests'
        assert isinstance(path, CleanupPath)
        assert path.root is root
        assert path.joinpath('a').root is root

    def test_path_properties(self, fs, site):
        fs.create_file(f'{site}/pkg/LICENSE', contents=b'')
        root = FolderRoot(site)
        path = root.path / 'pkg/LICENSE'
        assert path.name == 'LICENSE'
        assert path.suffix == ''
        assert str(path.subpath(root.path)) == 'pkg/LICENSE'
        assert path.subpath(root.path).root is root
