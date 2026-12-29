"""
Tests for the cleanup rules of every distribution (alasio/deploy_dev/cleanup/generic.py):

- the documentation files (licenses, readmes, changelogs) are removed by name;
- a file that may be imported is kept whatever its name;
- the Cython sources of a compiled extension are removed;
- both rules run on one walk of the tree.
"""
import pytest

from alasio.deploy_dev.cleanup.generic import cleanup_generic, is_cython_source, is_doc_file
from alasio.deploy_dev.cleanup.path import TreeRoot


def make_tree(files):
    """
    Build an install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


class TestPredicates:
    """The name and the extension of a file decide its rule."""

    @pytest.mark.parametrize('name, suffix, expected', [
        ('license', '', True),
        ('license.txt', '.txt', True),
        ('readme.rst', '.rst', True),
        ('changelog', '', True),
        # a file that may be imported is kept whatever its name
        ('license.py', '.py', False),
        ('readme.pyi', '.pyi', False),
        ('notice.pyd', '.pyd', False),
        ('module.py', '.py', False),
        ('table.txt', '.txt', False),
    ])
    def test_is_doc_file(self, name, suffix, expected):
        assert is_doc_file(name, suffix) is expected

    @pytest.mark.parametrize('suffix, expected', [
        ('.pyx', True),
        ('.pxd', True),
        ('.pxi', True),
        ('.py', False),
        ('', False),
    ])
    def test_is_cython_source(self, suffix, expected):
        assert is_cython_source(suffix) is expected


class TestCleanupGeneric:
    """Both rules run on one walk of the tree."""

    def test_removes_the_documentation_files(self):
        tree = make_tree([
            'pkg/__init__.py',
            'pkg/LICENSE',
            'pkg/licenses/LICENSE.txt',
            'pkg/README.rst',
            'pkg/CHANGELOG.md',
            'pkg-1.0.dist-info/METADATA',
            'pkg-1.0.dist-info/LICENSE',
            'pkg-1.0.dist-info/RECORD',
            'pkg/data/table.txt',
        ])
        root = TreeRoot(tree)
        cleanup_generic(root.path)
        assert sorted(tree) == [
            'pkg-1.0.dist-info/METADATA',
            'pkg-1.0.dist-info/RECORD',
            'pkg/__init__.py',
            'pkg/data/table.txt',
        ]

    def test_keeps_the_importable_files(self):
        """A file that may be imported is never removed by its name."""
        tree = make_tree(['pkg/LICENSE.py', 'pkg/readme.pyi', 'pkg/notice.pyd'])
        root = TreeRoot(tree)
        cleanup_generic(root.path)
        assert root.removed == []

    def test_removes_the_cython_sources(self):
        tree = make_tree([
            'pkg/__init__.py',
            'pkg/_speedups.pyx',
            'pkg/_speedups.pxd',
            'pkg/_speedups.pxi',
            'pkg/speedups.py',
        ])
        root = TreeRoot(tree)
        cleanup_generic(root.path)
        assert sorted(tree) == ['pkg/__init__.py', 'pkg/speedups.py']

    def test_removes_both_kinds_in_one_walk(self):
        tree = make_tree([
            'pkg/__init__.py',
            'pkg/README.rst',
            'pkg/_speedups.pyx',
            'pkg/README.py',
            'pkg/data/table.txt',
        ])
        root = TreeRoot(tree)
        cleanup_generic(root.path)
        assert sorted(tree) == ['pkg/README.py', 'pkg/__init__.py', 'pkg/data/table.txt']
        assert sorted(root.removed) == ['pkg/README.rst', 'pkg/_speedups.pyx']
