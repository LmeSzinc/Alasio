"""
Tests for the cleanup rules of the ASGI servers and web frameworks
(alasio/deploy_dev/cleanup/dep/cleanup_asgi.py):

- tornado: the test suite goes, the implementation and the testing helper stay;
- asgiref: the testing helper is the anchor of the rule;
- starlette, uvicorn, hypercorn, httptools, wsproto, websockets, pywebio: the
  audit found nothing to remove yet.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_asgi import (
    cleanup_asgiref, cleanup_httptools, cleanup_hypercorn, cleanup_pywebio, cleanup_starlette, cleanup_tornado,
    cleanup_uvicorn, cleanup_websockets, cleanup_wsproto
)
from alasio.testing.filesystem import fs  # noqa: F401

TORNADO_FILES = (
    'tornado/__init__.py',
    'tornado/ioloop.py',
    'tornado/testing.py',
    'tornado/test/__init__.py',
    'tornado/test/web_test.py',
    'tornado/test/testing_test.py',
)

ASGIREF_FILES = (
    'asgiref/__init__.py',
    'asgiref/sync.py',
    'asgiref/testing.py',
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


class TestCleanupTornado:
    """tornado drops its tests, the implementation and the testing helper stay."""

    def test_removes_the_tests(self):
        tree = make_tree(TORNADO_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'tornado', '6.3.1')
        assert sorted(tree) == [
            'tornado/__init__.py', 'tornado/ioloop.py', 'tornado/testing.py'
        ]
        assert root.missing == []

    def test_reports_the_testing_helper_anchor(self):
        tree = make_tree(['tornado/__init__.py', 'tornado/test/web_test.py'])
        root = cleanup_distribution(TreeRoot(tree), 'tornado', '6.3.1')
        assert sorted(tree) == ['tornado/__init__.py']
        assert root.missing == ['tornado/testing.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in TORNADO_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'tornado', '6.3.1')
        assert not os.path.exists(f'{site}/tornado/test')
        assert os.path.exists(f'{site}/tornado/testing.py')
        assert os.path.exists(f'{site}/tornado/ioloop.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('tornado') is cleanup_tornado


class TestCleanupAsgiref:
    """asgiref keeps everything and anchors its testing helper."""

    def test_keeps_the_package_and_the_helper(self):
        tree = make_tree(ASGIREF_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'asgiref', '3.6.0')
        assert sorted(tree) == sorted(ASGIREF_FILES)
        assert root.missing == []

    def test_reports_the_testing_helper_anchor(self):
        tree = make_tree(['asgiref/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'asgiref', '3.6.0')
        assert sorted(tree) == ['asgiref/__init__.py']
        assert root.missing == ['asgiref/testing.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in ASGIREF_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'asgiref', '3.6.0')
        assert os.path.exists(f'{site}/asgiref/testing.py')
        assert os.path.exists(f'{site}/asgiref/sync.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('asgiref') is cleanup_asgiref


class TestEmptyRules:
    """The ASGI distributions whose wheels ship nothing to remove keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('starlette', cleanup_starlette),
            ('uvicorn', cleanup_uvicorn),
            ('hypercorn', cleanup_hypercorn),
            ('httptools', cleanup_httptools),
            ('wsproto', cleanup_wsproto),
            ('websockets', cleanup_websockets),
            ('pywebio', cleanup_pywebio),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{name}/__init__.py', f'{name}/data.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestAsgiNames:
    """The ASGI distributions are registered under their own normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('Starlette', cleanup_starlette),
            ('HyperCorn', cleanup_hypercorn),
            ('WebSockets', cleanup_websockets),
            ('PyWebIO', cleanup_pywebio),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
