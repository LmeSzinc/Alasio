"""
Tests for the cleanup rules of the bundled standard library
(alasio/deploy_dev/cleanup/cleanup_stdlib.py).

The layout of the tests is the layout of the python-build-standalone builds of
py38deps (the cp313 environment): Lib/ holds the standard library, tcl/ holds
tk, tix and tcl. The test suites of the modules are stripped by that build, so
a rule that names one of them is covered by a layout that has it.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot
from alasio.deploy_dev.cleanup.dep.cleanup_stdlib import cleanup_python_lib, cleanup_tcl
from alasio.testing.filesystem import fs  # noqa: F401

# The standard library files of the tests: the parts the rules remove and the
# parts a runtime reads
LIB_FILES = (
    'os.py',
    'site.py',
    'ensurepip/__init__.py',
    'ensurepip/_bundled/pip-24.0-py3-none-any.whl',
    'venv/__init__.py',
    'venv/scripts/common/Activate.ps1',
    'turtledemo/__main__.py',
    'idlelib/idle.py',
    'idlelib/NEWS.txt',
    'idlelib/help.html',
    'idlelib/Icons/README.txt',
    'idlelib/idle_test/test_a.py',
    'tkinter/__init__.py',
    'unittest/__init__.py',
    'ctypes/__init__.py',
)

# The tcl runtime of the tests
TCL_FILES = (
    'tcl8.6/init.tcl',
    'tk8.6/tk.tcl',
    'tk8.6/license.terms',
    'tk8.6/demos/foo.tcl',
    'tk8.6/images/logo.gif',
    'tix8.4.3/tix.tcl',
    'tix8.4.3/demos/foo.tcl',
    'tix8.4.3/bitmaps/logo.xbm',
)


@pytest.fixture
def python(fs):
    """
    The folder of a bundled python of the tests.

    Args:
        fs (FakeFilesystem): Active fake filesystem

    Returns:
        str: Path of the folder, holding Lib/ and tcl/
    """
    root = f'{fs.root_dir.path}/python'
    fs.create_dir(root)
    return root


def create_files(fake, root, files):
    """
    Create the files of a tree of the tests.

    Args:
        fake (FakeFilesystem): Active fake filesystem
        root (str): Folder the files are created in
        files (Iterable[str]): Paths relative to the folder
    """
    for path in files:
        fake.create_file(f'{root}/{path}', contents=b'')


def relative(paths, root):
    """
    The paths removed by a cleanup, relative to the cleaned root.

    Args:
        paths (Iterable[str]): Absolute paths removed
        root (str): Path of the cleaned root

    Returns:
        set[str]: Paths relative to the root
    """
    return {path[len(root) + 1:] for path in paths}


class TestCleanupPythonLib:
    """The standard library of the bundled python is cleaned of its dev parts."""

    def test_removes_the_parts_the_runtime_never_reads(self, fs, python):
        lib = f'{python}/Lib'
        create_files(fs, lib, LIB_FILES)
        root = FolderRoot(lib)
        cleanup_python_lib(root.path, '3.13')
        assert relative(root.removed, lib) == {
            'ensurepip',
            'venv',
            'turtledemo',
            'idlelib/idle_test',
            'idlelib/NEWS.txt',
            'idlelib/help.html',
            'idlelib/Icons/README.txt',
        }
        assert root.missing == []
        # the modules the runtime imports are untouched
        for path in ('os.py', 'site.py', 'idlelib/idle.py', 'tkinter/__init__.py',
                     'unittest/__init__.py', 'ctypes/__init__.py'):
            assert os.path.exists(f'{lib}/{path}')

    def test_removes_the_test_suites_of_the_modules(self, fs, python):
        lib = f'{python}/Lib'
        create_files(fs, lib, LIB_FILES + (
            'ctypes/test/test_a.py',
            'distutils/test/test_a.py',
            'distutils/tests/test_a.py',
            'lib2to3/tests/test_a.py',
            'sqlite3/test/test_a.py',
            'tkinter/test/test_a.py',
            'unittest/test/test_a.py',
        ))
        root = FolderRoot(lib)
        cleanup_python_lib(root.path, '3.13')
        assert relative(root.removed, lib) >= {
            'ctypes/test',
            'distutils/test',
            'distutils/tests',
            'lib2to3/tests',
            'sqlite3/test',
            'tkinter/test',
            'unittest/test',
        }

    def test_a_layout_without_the_removed_parts_is_a_noop(self, fs, python):
        """A build that ships none of the parts (python-build-standalone) is fine."""
        lib = f'{python}/Lib'
        create_files(fs, lib, ('os.py', 'site.py', 'tkinter/__init__.py'))
        root = FolderRoot(lib)
        cleanup_python_lib(root.path, '3.14')
        assert root.removed == []
        assert root.missing == []

    def test_reports_a_root_without_os_py(self, fs, python):
        """os.py names the root: a rule pointed at another folder has to say so."""
        lib = f'{python}/Lib'
        create_files(fs, lib, ('site.py',))
        root = FolderRoot(lib)
        cleanup_python_lib(root.path, '3.13')
        assert root.missing == [f'{lib}/os.py']

    def test_dry_run_leaves_the_folder(self, fs, python):
        lib = f'{python}/Lib'
        create_files(fs, lib, LIB_FILES)
        root = FolderRoot(lib, dry_run=True)
        cleanup_python_lib(root.path, '3.13')
        assert relative(root.removed, lib) == {
            'ensurepip',
            'venv',
            'turtledemo',
            'idlelib/idle_test',
            'idlelib/NEWS.txt',
            'idlelib/help.html',
            'idlelib/Icons/README.txt',
        }
        for path in LIB_FILES:
            assert os.path.exists(f'{lib}/{path}')

    def test_the_rule_runs_on_an_install_tree(self):
        """The same rule cleans the install tree of a pack entry by entry."""
        tree = {path: 'content' for path in LIB_FILES}
        root = TreeRoot(tree)
        cleanup_python_lib(root.path, '3.13')
        assert sorted(root.removed) == sorted([
            'ensurepip/__init__.py',
            'ensurepip/_bundled/pip-24.0-py3-none-any.whl',
            'venv/__init__.py',
            'venv/scripts/common/Activate.ps1',
            'turtledemo/__main__.py',
            'idlelib/NEWS.txt',
            'idlelib/help.html',
            'idlelib/Icons/README.txt',
            'idlelib/idle_test/test_a.py',
        ])
        assert 'os.py' in tree
        assert root.missing == []


class TestCleanupTcl:
    """The tcl runtime of the bundled python is cleaned of its demos."""

    def test_removes_the_demos_images_and_license(self, fs, python):
        tcl = f'{python}/tcl'
        create_files(fs, tcl, TCL_FILES)
        root = FolderRoot(tcl)
        cleanup_tcl(root.path, '3.13')
        assert relative(root.removed, tcl) == {
            'tk8.6/demos',
            'tk8.6/images',
            'tk8.6/license.terms',
            'tix8.4.3/demos',
        }
        assert root.missing == []
        for path in ('tcl8.6/init.tcl', 'tk8.6/tk.tcl', 'tix8.4.3/tix.tcl',
                     'tix8.4.3/bitmaps/logo.xbm'):
            assert os.path.exists(f'{tcl}/{path}')

    def test_a_python_without_tk_is_a_noop(self, fs, python):
        """The 3.14 build has no tcl folder at all."""
        root = FolderRoot(f'{python}/tcl')
        cleanup_tcl(root.path, '3.14')
        assert root.removed == []
        assert root.missing == []

    def test_dry_run_leaves_the_folder(self, fs, python):
        tcl = f'{python}/tcl'
        create_files(fs, tcl, TCL_FILES)
        root = FolderRoot(tcl, dry_run=True)
        cleanup_tcl(root.path, '3.13')
        assert relative(root.removed, tcl) == {
            'tk8.6/demos',
            'tk8.6/images',
            'tk8.6/license.terms',
            'tix8.4.3/demos',
        }
        for path in TCL_FILES:
            assert os.path.exists(f'{tcl}/{path}')
