"""
Tests for the cleanup rules of the file format, serialization and compression
libraries (alasio/deploy_dev/cleanup/dep/cleanup_file.py).
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_file import (
    cleanup_aiofiles, cleanup_flatbuffers, cleanup_lz4, cleanup_msgpack, cleanup_msgspec, cleanup_msgspecerror,
    cleanup_protobuf, cleanup_pydantic, cleanup_pydantic_core, cleanup_pyelftools, cleanup_python_dotenv,
    cleanup_pyyaml, cleanup_tomli, cleanup_xmltodict, cleanup_zstandard
)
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


DELETIONS = [
    (
        'protobuf', cleanup_protobuf,
        ['google/protobuf/__init__.py', 'google/protobuf/internal/__init__.py',
         'google/protobuf/internal/_parameterized.py', 'google/protobuf/message.py',
         'google/protobuf/descriptor.py'],
        ['google/protobuf/internal/_parameterized.py'],
        ['google/protobuf/__init__.py', 'google/protobuf/internal/__init__.py',
         'google/protobuf/message.py', 'google/protobuf/descriptor.py'],
        'google/protobuf/__init__.py',
    ),
]


class TestCleanupFileDeletions:
    """The file format libraries drop their test helpers, their packages stay."""

    @pytest.mark.parametrize('name, rule, files, removed, survivors, anchor', DELETIONS)
    def test_removes_the_test_helper(self, name, rule, files, removed, survivors, anchor):
        assert rule_of(name) is rule
        tree = make_tree(files)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == sorted(survivors)
        assert root.missing == []

    @pytest.mark.parametrize('name, rule, files, removed, survivors, anchor', DELETIONS)
    def test_reports_the_anchor_when_missing(self, name, rule, files, removed, survivors, anchor):
        tree = make_tree([
            path for path in files
            if any(path == prefix or path.startswith(prefix + '/') for prefix in removed)
        ])
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == []
        assert root.missing == [anchor]

    @pytest.mark.parametrize('name, rule, files, removed, survivors, anchor', DELETIONS)
    def test_cleans_a_folder(self, name, rule, files, removed, survivors, anchor, fs):
        site = f'{fs.root_dir.path}/site'
        for path in files:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, name, '1.0')
        for path in removed:
            assert not os.path.exists(f'{site}/{path}')
        for path in survivors:
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []


class TestCleanupFileAnchors:
    """The protobuf rule keeps the namespace package anchor."""

    def test_keeps_the_anchor(self):
        tree = make_tree(['placeholder/data.py', 'google/protobuf/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'protobuf', '1.0')
        assert sorted(tree) == sorted(['placeholder/data.py', 'google/protobuf/__init__.py'])
        assert root.missing == []

    def test_reports_the_missing_anchor(self):
        tree = make_tree(['google/protobuf/message.py'])
        root = cleanup_distribution(TreeRoot(tree), 'protobuf', '1.0')
        assert sorted(tree) == ['google/protobuf/message.py']
        assert root.missing == ['google/protobuf/__init__.py']


class TestEmptyRules:
    """The file format libraries whose wheels ship nothing to remove keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('pyyaml', cleanup_pyyaml),
            ('tomli', cleanup_tomli),
            ('msgpack', cleanup_msgpack),
            ('msgspec', cleanup_msgspec),
            ('msgspecerror', cleanup_msgspecerror),
            ('flatbuffers', cleanup_flatbuffers),
            ('lz4', cleanup_lz4),
            ('zstandard', cleanup_zstandard),
            ('xmltodict', cleanup_xmltodict),
            ('pyelftools', cleanup_pyelftools),
            ('python-dotenv', cleanup_python_dotenv),
            ('aiofiles', cleanup_aiofiles),
            ('pydantic', cleanup_pydantic),
            ('pydantic-core', cleanup_pydantic_core),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{name}/__init__.py', f'{name}/data.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestFileNames:
    """The file format distributions are registered under their own normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('PyYAML', cleanup_pyyaml),
            ('MsgSpecError', cleanup_msgspecerror),
            ('MSGSPECERROR', cleanup_msgspecerror),
            ('python_dotenv', cleanup_python_dotenv),
            ('pydantic_core', cleanup_pydantic_core),
            ('PyElfTools', cleanup_pyelftools),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
