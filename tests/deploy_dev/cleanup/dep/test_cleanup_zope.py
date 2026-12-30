"""
Tests for the cleanup rules of the zope event and interface libraries
(alasio/deploy_dev/cleanup/dep/cleanup_zope.py).
"""
import os

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_zope import cleanup_zope_event, cleanup_zope_interface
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


ZOPE_EVENT_FILES = (
    'zope/event/__init__.py',
    'zope/event/classhandler.py',
    'zope/event/tests.py',
)

ZOPE_INTERFACE_FILES = (
    'zope/interface/__init__.py',
    'zope/interface/_zope_interface_coptimizations.c',
    'zope/interface/_zope_interface_coptimizations.cp311-win_amd64.pyd',
    'zope/interface/adapter.py',
    'zope/interface/tests/__init__.py',
    'zope/interface/tests/test_adapter.py',
    'zope/interface/common/__init__.py',
    'zope/interface/common/builtins.py',
    'zope/interface/common/tests/__init__.py',
    'zope/interface/common/tests/test_builtins.py',
)


class TestCleanupZopeEvent:
    """zope-event drops its test module, the dispatcher stays."""

    def test_removes_the_tests(self):
        tree = make_tree(ZOPE_EVENT_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'zope-event', '4.5.0')
        assert sorted(tree) == ['zope/event/__init__.py', 'zope/event/classhandler.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['zope/event/tests.py'])
        root = cleanup_distribution(TreeRoot(tree), 'zope-event', '4.5.0')
        assert sorted(tree) == []
        assert root.missing == ['zope/event/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in ZOPE_EVENT_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'zope-event', '4.5.0')
        assert not os.path.exists(f'{site}/zope/event/tests.py')
        assert os.path.exists(f'{site}/zope/event/__init__.py')
        assert os.path.exists(f'{site}/zope/event/classhandler.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('zope-event') is cleanup_zope_event
        assert rule_of('zope.event') is cleanup_zope_event
        assert rule_of('Zope_Event') is cleanup_zope_event


class TestCleanupZopeInterface:
    """zope-interface drops its test suites, the interface library stays."""

    def test_removes_the_tests(self):
        tree = make_tree(ZOPE_INTERFACE_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'zope-interface', '5.4.0')
        assert sorted(tree) == [
            'zope/interface/__init__.py',
            'zope/interface/_zope_interface_coptimizations.c',
            'zope/interface/_zope_interface_coptimizations.cp311-win_amd64.pyd',
            'zope/interface/adapter.py',
            'zope/interface/common/__init__.py',
            'zope/interface/common/builtins.py',
        ]
        assert root.missing == []

    def test_reports_the_anchors_when_missing(self):
        tree = make_tree([
            'zope/interface/tests/test_adapter.py',
            'zope/interface/common/tests/test_builtins.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'zope-interface', '5.4.0')
        assert sorted(tree) == []
        assert root.missing == [
            'zope/interface/__init__.py',
            'zope/interface/common/__init__.py',
        ]

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in ZOPE_INTERFACE_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'zope-interface', '5.4.0')
        assert not os.path.exists(f'{site}/zope/interface/tests')
        assert not os.path.exists(f'{site}/zope/interface/common/tests')
        assert os.path.exists(f'{site}/zope/interface/__init__.py')
        assert os.path.exists(f'{site}/zope/interface/common/__init__.py')
        assert os.path.exists(f'{site}/zope/interface/adapter.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('zope-interface') is cleanup_zope_interface
        assert rule_of('zope.interface') is cleanup_zope_interface
        assert rule_of('Zope_Interface') is cleanup_zope_interface
