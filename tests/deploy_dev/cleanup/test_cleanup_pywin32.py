"""
Tests for the cleanup rules of the Windows COM and Win32 API binding library
(alasio/deploy_dev/cleanup/dep/cleanup_pywin32.py).
"""
import os

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_pywin32 import cleanup_pywin32
from alasio.testing.filesystem import fs  # noqa: F401


def make_tree(files):
    """
    Build the install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


PYWIN32_FILES = (
    'PyWin32.chm',
    'adodbapi/__init__.py',
    'adodbapi/examples/example.py',
    'adodbapi/test/test_adodbapi.py',
    'isapi/__init__.py',
    'isapi/isapicon.py',
    'isapi/doc/isapi.html',
    'isapi/samples/redirector.py',
    'isapi/test/extension_simple.py',
    'pythoncom.py',
    'pythonwin/pywin/__init__.py',
    'pythonwin/pywin/Demos/dlgtest.py',
    'win32/Demos/demo.py',
    'win32/test/test_win32api.py',
    'win32/lib/win32api.pyd',
    'win32com/__init__.py',
    'win32com/HTML/PythonCOM.html',
    'win32com/demos/demos.py',
    'win32com/test/test_pycomtest.py',
    'win32comext/adsi/__init__.py',
    'win32comext/adsi/demos/ldap.py',
    'win32comext/authorization/__init__.py',
    'win32comext/authorization/demos/demo.py',
    'win32comext/axcontrol/__init__.py',
    'win32comext/axcontrol/demos/demo.py',
    'win32comext/axdebug/__init__.py',
    'win32comext/axdebug/Test/test.py',
    'win32comext/axscript/__init__.py',
    'win32comext/axscript/Demos/client/ie/docwrite.htm',
    'win32comext/axscript/demos/client/ie/docwrite.htm',
    'win32comext/axscript/test/test_axscript.py',
    'win32comext/bits/__init__.py',
    'win32comext/bits/test/test_bits.py',
    'win32comext/ifilter/__init__.py',
    'win32comext/ifilter/demo/filterDemo.py',
    'win32comext/ifilter/demos/filterDemo.py',
    'win32comext/ifilter/test/test.py',
    'win32comext/mapi/__init__.py',
    'win32comext/mapi/demos/demo.py',
    'win32comext/shell/__init__.py',
    'win32comext/shell/demos/servers/execute.py',
    'win32comext/shell/test/test_shell.py',
)

PYWIN32_SURVIVORS = (
    'adodbapi/__init__.py',
    'isapi/__init__.py',
    'isapi/isapicon.py',
    'pythoncom.py',
    'pythonwin/pywin/__init__.py',
    'win32/lib/win32api.pyd',
    'win32com/__init__.py',
    'win32comext/adsi/__init__.py',
    'win32comext/authorization/__init__.py',
    'win32comext/axcontrol/__init__.py',
    'win32comext/axdebug/__init__.py',
    'win32comext/axscript/__init__.py',
    'win32comext/bits/__init__.py',
    'win32comext/ifilter/__init__.py',
    'win32comext/mapi/__init__.py',
    'win32comext/shell/__init__.py',
)


class TestCleanupPywin32:
    """pywin32 drops its tests, demos and documentation."""

    def test_removes_the_tests_demos_and_docs(self):
        tree = make_tree(PYWIN32_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'pywin32', '301')
        assert sorted(tree) == sorted(PYWIN32_SURVIVORS)
        assert root.missing == []

    def test_reports_the_anchors_when_missing(self):
        tree = make_tree([
            'PyWin32.chm',
            'adodbapi/examples/example.py',
            'isapi/samples/redirector.py',
            'pythonwin/pywin/Demos/dlgtest.py',
            'win32/Demos/demo.py',
            'win32com/demos/demos.py',
            'win32comext/shell/test/test_shell.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'pywin32', '301')
        assert sorted(tree) == []
        assert root.missing == [
            'adodbapi/__init__.py',
            'isapi/__init__.py',
            'pythoncom.py',
            'pythonwin/pywin/__init__.py',
            'win32com/__init__.py',
        ]

    def test_a_wheel_without_the_chm_is_untouched(self):
        tree = make_tree([
            'adodbapi/__init__.py',
            'isapi/__init__.py',
            'pythoncom.py',
            'pythonwin/pywin/__init__.py',
            'win32com/__init__.py',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), 'pywin32', '307')
        assert sorted(tree) == original
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in PYWIN32_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'pywin32', '301')
        for path in ('PyWin32.chm', 'adodbapi/examples', 'adodbapi/test',
                     'isapi/doc', 'isapi/samples', 'isapi/test',
                     'pythonwin/pywin/Demos', 'win32/Demos', 'win32/test',
                     'win32com/HTML', 'win32com/demos', 'win32com/test',
                     'win32comext/axscript/Demos', 'win32comext/axscript/demos',
                     'win32comext/ifilter/demo', 'win32comext/ifilter/demos',
                     'win32comext/shell/test'):
            assert not os.path.exists(f'{site}/{path}')
        for path in PYWIN32_SURVIVORS:
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('pywin32') is cleanup_pywin32
        assert rule_of('PyWin32') is cleanup_pywin32
