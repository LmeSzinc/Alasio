"""
Tests for the cleanup rules of the logging and terminal output libraries
(alasio/deploy_dev/cleanup/dep/cleanup_log.py):

- coloredlogs: the test module goes, the package stays;
- colorama: the tests go, the package stays;
- logzero, rich: the audit found nothing to remove.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_log import (
    cleanup_colorama, cleanup_coloredlogs, cleanup_logzero, cleanup_rich
)
from alasio.testing.filesystem import fs  # noqa: F401

COLOREDLOGS_FILES = (
    'coloredlogs/__init__.py',
    'coloredlogs/cli.py',
    'coloredlogs/tests.py',
)

COLORAMA_FILES = (
    'colorama/__init__.py',
    'colorama/ansi.py',
    'colorama/tests/__init__.py',
    'colorama/tests/ansi_test.py',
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


class TestCleanupColoredlogs:
    """coloredlogs drops its test module, the package stays."""

    def test_removes_the_test_module(self):
        tree = make_tree(COLOREDLOGS_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'coloredlogs', '15.0.1')
        assert sorted(tree) == ['coloredlogs/__init__.py', 'coloredlogs/cli.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['coloredlogs/tests.py'])
        root = cleanup_distribution(TreeRoot(tree), 'coloredlogs', '15.0.1')
        assert sorted(tree) == []
        assert root.missing == ['coloredlogs/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in COLOREDLOGS_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'coloredlogs', '15.0.1')
        assert not os.path.exists(f'{site}/coloredlogs/tests.py')
        assert os.path.exists(f'{site}/coloredlogs/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('coloredlogs') is cleanup_coloredlogs


class TestCleanupColorama:
    """colorama drops its tests, the package stays."""

    def test_removes_the_tests(self):
        tree = make_tree(COLORAMA_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'colorama', '0.4.6')
        assert sorted(tree) == ['colorama/__init__.py', 'colorama/ansi.py']
        assert root.missing == []

    def test_versions_without_tests_are_a_no_op(self):
        tree = make_tree(['colorama/__init__.py', 'colorama/ansi.py'])
        root = cleanup_distribution(TreeRoot(tree), 'colorama', '0.4.5')
        assert sorted(tree) == ['colorama/__init__.py', 'colorama/ansi.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['colorama/tests/ansi_test.py'])
        root = cleanup_distribution(TreeRoot(tree), 'colorama', '0.4.6')
        assert sorted(tree) == []
        assert root.missing == ['colorama/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in COLORAMA_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'colorama', '0.4.6')
        assert not os.path.exists(f'{site}/colorama/tests')
        assert os.path.exists(f'{site}/colorama/ansi.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('colorama') is cleanup_colorama


class TestEmptyRules:
    """The log distributions whose wheels ship nothing to remove keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('logzero', cleanup_logzero),
            ('rich', cleanup_rich),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{name}/__init__.py', f'{name}/data.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestLogNames:
    """The log distributions are registered under their own normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('ColoredLogs', cleanup_coloredlogs),
            ('Colorama', cleanup_colorama),
            ('Rich', cleanup_rich),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
