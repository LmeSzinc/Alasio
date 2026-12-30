"""
Tests for the cleanup rules of the asynchronous and coroutine foundation
libraries (alasio/deploy_dev/cleanup/dep/cleanup_async.py):

- sniffio, trio, async-generator, gevent, greenlet: the test suites go, the
  packages and the testing helpers stay;
- anyio, outcome, priority, taskgroup, exceptiongroup: the audit found nothing
  to remove.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_async import (
    cleanup_anyio, cleanup_async_generator, cleanup_exceptiongroup, cleanup_gevent, cleanup_greenlet, cleanup_outcome,
    cleanup_priority, cleanup_sniffio, cleanup_taskgroup, cleanup_trio
)
from alasio.testing.filesystem import fs  # noqa: F401

SNIFFIO_FILES = (
    'sniffio/__init__.py',
    'sniffio/_impl.py',
    'sniffio/_tests/__init__.py',
    'sniffio/_tests/test_sniffio.py',
)

TRIO_FILES = (
    'trio/__init__.py',
    'trio/_core/__init__.py',
    'trio/testing/__init__.py',
    'trio/testing/_checkpoints.py',
    'trio/tests/__init__.py',
    'trio/tests/test_abc.py',
    'trio/_core/tests/__init__.py',
    'trio/_core/tests/tutil.py',
    'trio/_tests/__init__.py',
    'trio/_tests/test_abc.py',
    'trio/_core/_tests/__init__.py',
    'trio/_core/_tests/tutil.py',
)

ASYNC_GENERATOR_FILES = (
    'async_generator/__init__.py',
    'async_generator/_impl.py',
    'async_generator/_tests/__init__.py',
    'async_generator/_tests/test_async_generator.py',
)

GEVENT_FILES = (
    'gevent/__init__.py',
    'gevent/hub.py',
    'gevent/testing/__init__.py',
    'gevent/testing/sysinfo.py',
    'gevent/tests/__init__.py',
    'gevent/tests/test__greenlet.py',
)

GREENLET_FILES = (
    'greenlet/__init__.py',
    'greenlet/greenlet.cp38-win_amd64.pyd',
    'greenlet/tests/__init__.py',
    'greenlet/tests/test_greenlet.py',
)


def make_tree(files):
    """
    Build the install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


class TestCleanupSniffio:
    """sniffio drops its tests, the implementation stays."""

    def test_removes_the_tests(self):
        tree = make_tree(SNIFFIO_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'sniffio', '1.3.1')
        assert sorted(tree) == ['sniffio/__init__.py', 'sniffio/_impl.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['sniffio/_tests/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'sniffio', '1.3.1')
        assert sorted(tree) == []
        assert root.missing == ['sniffio/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in SNIFFIO_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'sniffio', '1.3.1')
        assert not os.path.exists(f'{site}/sniffio/_tests')
        assert os.path.exists(f'{site}/sniffio/_impl.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('sniffio') is cleanup_sniffio


class TestCleanupTrio:
    """trio drops both test layouts, the implementation and testing stay."""

    def test_removes_both_test_layouts(self):
        tree = make_tree(TRIO_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'trio', '0.35.0')
        assert sorted(tree) == [
            'trio/__init__.py', 'trio/_core/__init__.py',
            'trio/testing/__init__.py', 'trio/testing/_checkpoints.py',
        ]
        assert root.missing == []

    def test_removes_the_older_layout(self):
        tree = make_tree([path for path in TRIO_FILES if 'tests/' in path and '_tests/' not in path])
        root = cleanup_distribution(TreeRoot(tree), 'trio', '0.22.0')
        assert sorted(tree) == []
        assert root.missing == ['trio/testing/__init__.py']

    def test_reports_the_testing_anchor(self):
        tree = make_tree(['trio/_tests/test_abc.py'])
        root = cleanup_distribution(TreeRoot(tree), 'trio', '0.35.0')
        assert sorted(tree) == []
        assert root.missing == ['trio/testing/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in TRIO_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'trio', '0.35.0')
        for removed in ('trio/tests', 'trio/_core/tests', 'trio/_tests', 'trio/_core/_tests'):
            assert not os.path.exists(f'{site}/{removed}')
        assert os.path.exists(f'{site}/trio/testing/__init__.py')
        assert os.path.exists(f'{site}/trio/_core/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('trio') is cleanup_trio


class TestCleanupAsyncGenerator:
    """async-generator drops its tests."""

    def test_removes_the_tests(self):
        tree = make_tree(ASYNC_GENERATOR_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'async-generator', '1.10')
        assert sorted(tree) == ['async_generator/__init__.py', 'async_generator/_impl.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['async_generator/_tests/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'async-generator', '1.10')
        assert sorted(tree) == []
        assert root.missing == ['async_generator/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in ASYNC_GENERATOR_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'async-generator', '1.10')
        assert not os.path.exists(f'{site}/async_generator/_tests')
        assert os.path.exists(f'{site}/async_generator/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('async-generator') is cleanup_async_generator


class TestCleanupGevent:
    """gevent drops its tests, the hub and gevent/testing stay."""

    def test_removes_the_tests(self):
        tree = make_tree(GEVENT_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'gevent', '21.12.0')
        assert sorted(tree) == [
            'gevent/__init__.py', 'gevent/hub.py',
            'gevent/testing/__init__.py', 'gevent/testing/sysinfo.py',
        ]
        assert root.missing == []

    def test_reports_the_testing_anchor(self):
        tree = make_tree(['gevent/__init__.py', 'gevent/tests/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'gevent', '21.12.0')
        assert sorted(tree) == ['gevent/__init__.py']
        assert root.missing == ['gevent/testing/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in GEVENT_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'gevent', '21.12.0')
        assert not os.path.exists(f'{site}/gevent/tests')
        assert os.path.exists(f'{site}/gevent/testing/__init__.py')
        assert os.path.exists(f'{site}/gevent/hub.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('gevent') is cleanup_gevent


class TestCleanupGreenlet:
    """greenlet drops its tests, the compiled extension stays."""

    def test_removes_the_tests(self):
        tree = make_tree(GREENLET_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'greenlet', '3.5.6')
        assert sorted(tree) == [
            'greenlet/__init__.py', 'greenlet/greenlet.cp38-win_amd64.pyd'
        ]
        assert root.missing == []

    def test_old_layout_without_package_dir_is_a_no_op(self):
        tree = make_tree(['greenlet.cp38-win_amd64.pyd'])
        root = cleanup_distribution(TreeRoot(tree), 'greenlet', '0.4.15')
        assert sorted(tree) == ['greenlet.cp38-win_amd64.pyd']
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in GREENLET_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'greenlet', '3.5.6')
        assert not os.path.exists(f'{site}/greenlet/tests')
        assert os.path.exists(f'{site}/greenlet/greenlet.cp38-win_amd64.pyd')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('greenlet') is cleanup_greenlet


class TestEmptyRules:
    """The async distributions whose wheels ship nothing to remove keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('anyio', cleanup_anyio),
            ('outcome', cleanup_outcome),
            ('priority', cleanup_priority),
            ('taskgroup', cleanup_taskgroup),
            ('exceptiongroup', cleanup_exceptiongroup),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{name}/__init__.py', f'{name}/data.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestAsyncNames:
    """The async distributions are registered under their own normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('AnyIO', cleanup_anyio),
            ('Async_Generator', cleanup_async_generator),
            ('GEVENT', cleanup_gevent),
            ('GreenLet', cleanup_greenlet),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
