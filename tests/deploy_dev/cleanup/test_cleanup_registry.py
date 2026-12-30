"""
Tests for the registry of the cleanup rules (alasio/deploy_dev/cleanup/registry.py)
and the two entry points that run the rules (alasio/deploy_dev/cleanup/__init__.py).
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from alasio.deploy_dev.cleanup import (
    RULES, FolderRoot, TreeRoot, cleanup_all, cleanup_distribution, dep, registry, rule_of
)
from alasio.testing.filesystem import fs  # noqa: F401


@pytest.fixture
def rules(monkeypatch):
    """
    An empty registry for one test, with the lazy loader disabled.

    The rule modules of the project register on import and are loaded on the
    first lookup: the fixture keeps the loader from importing them and starts
    from an empty registry so the rules of the project neither answer nor
    collide.

    Args:
        monkeypatch (MonkeyPatch): Pytest fixture

    Returns:
        dict: The registry of the test
    """
    empty = {}
    monkeypatch.setattr(registry, 'RULES', empty)
    monkeypatch.setattr(dep.load_rules, 'has_run', True)
    return empty


def make_tree(files):
    """
    Build an install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


class TestCleanupRule:
    """The decorator registers a rule by the PEP 503 name of its distribution."""

    def test_register_by_normalized_name(self, rules):
        @registry.cleanup_rule('Ruamel.YAML')
        def cleanup_ruamel(root, version):
            pass

        assert registry.RULES == {'ruamel-yaml': cleanup_ruamel}
        assert rule_of('ruamel.yaml') is cleanup_ruamel
        assert rule_of('Ruamel_YAML') is cleanup_ruamel

    def test_several_names(self, rules):
        """The variants of a distribution share one rule."""
        @registry.cleanup_rule('opencv-python', 'opencv-python-headless')
        def cleanup_opencv(root, version):
            pass

        assert registry.RULES == {
            'opencv-python': cleanup_opencv,
            'opencv-python-headless': cleanup_opencv,
        }

    def test_duplicate_name_raises(self, rules):
        @registry.cleanup_rule('h11')
        def cleanup_one(root, version):
            pass

        def cleanup_two(root, version):
            pass

        with pytest.raises(ValueError, match='Duplicate cleanup rule of "h11"'):
            registry.cleanup_rule('h11')(cleanup_two)
        assert registry.RULES['h11'] is cleanup_one

    def test_no_name_raises(self, rules):
        with pytest.raises(ValueError):
            registry.cleanup_rule()

    def test_unknown_distribution(self, rules):
        assert rule_of('unknown') is None


class TestCleanupDistribution:
    """One distribution is cleaned by the generic rules and its own."""

    def test_rule_runs_with_the_version(self, rules):
        calls = []

        @registry.cleanup_rule('h11')
        def cleanup_h11(root, version):
            calls.append(str(root))
            (root / 'h11/tests').folder_rmtree()

        tree = make_tree(['h11/__init__.py', 'h11/tests/test_a.py', 'h11/LICENSE'])
        root = TreeRoot(tree)
        cleanup_distribution(root, 'h11', '0.14.0')
        assert calls == ['']
        assert sorted(tree) == ['h11/__init__.py']

    def test_distribution_without_a_rule(self, rules):
        """A distribution without a rule of its own is cleaned by the generic rules."""
        tree = make_tree(['other/__init__.py', 'other/LICENSE'])
        root = TreeRoot(tree)
        cleanup_distribution(root, 'other', '1.0')
        assert sorted(tree) == ['other/__init__.py']


class TestCleanupAll:
    """Every installed distribution of a tree is cleaned."""

    def test_runs_the_rule_of_each_installed_distribution(self, rules):
        calls = []

        @registry.cleanup_rule('h11')
        def cleanup_h11(root, version):
            calls.append(('h11', version))
            (root / 'h11/tests').folder_rmtree()

        @registry.cleanup_rule('trio')
        def cleanup_trio(root, version):
            calls.append(('trio', version))
            (root / 'trio/_tests').folder_rmtree()

        tree = make_tree([
            'h11/__init__.py', 'h11/tests/test_a.py',
            'trio/__init__.py', 'trio/_tests/test_b.py',
            'click/__init__.py', 'click/testing.py',
        ])
        root = TreeRoot(tree, name='h11', version='0.14.0')
        cleanup_all(root)
        # the tree holds one installed distribution, the rule of the other
        # one does not run
        assert calls == [('h11', '0.14.0')]
        assert sorted(tree) == [
            'click/__init__.py', 'click/testing.py',
            'h11/__init__.py',
            'trio/__init__.py', 'trio/_tests/test_b.py',
        ]

    def test_a_rule_registered_twice_runs_once(self, rules):
        calls = []

        @registry.cleanup_rule('opencv-python', 'opencv-python-headless')
        def cleanup_opencv(root, version):
            calls.append(version)
            (root / 'cv2/data').folder_rmtree()

        tree = make_tree(['cv2/__init__.py', 'cv2/data/haarcascade.xml'])
        root = TreeRoot(tree)
        root.installed = {
            'opencv-python': '4.10.0.84',
            'opencv-python-headless': '4.10.0.84',
        }
        cleanup_all(root)
        assert calls == ['4.10.0.84']
        assert sorted(tree) == ['cv2/__init__.py']

    def test_the_folder_takes_the_versions_from_the_metadata(self, rules, fs):
        """A FolderRoot names the distributions it holds, with their versions."""
        calls = []

        @registry.cleanup_rule('h11')
        def cleanup_h11(root, version):
            calls.append(version)
            (root / 'h11/tests').folder_rmtree()

        site = f'{fs.root_dir.path}/site'
        fs.create_file(f'{site}/h11-0.14.0.dist-info/METADATA', contents=b'')
        fs.create_file(f'{site}/h11/tests/test_a.py', contents=b'')
        root = FolderRoot(site)
        cleanup_all(root)
        assert calls == ['0.14.0']
        assert not os.path.exists(f'{site}/h11/tests')


class TestLazyLoading:
    """Importing the package loads no rule, the first lookup does."""

    def test_import_then_lookup(self):
        code = (
            'import sys\n'
            'import alasio.deploy_dev.cleanup as cleanup\n'
            'loaded = sorted(n for n in sys.modules if n.startswith("alasio.deploy_dev.cleanup.dep.cleanup_"))\n'
            'print("IMPORT", len(cleanup.RULES), loaded)\n'
            'rule = cleanup.rule_of("h11")\n'
            'print("LOOKUP", len(cleanup.RULES) > 0, rule.__name__)\n'
        )
        result = subprocess.run(
            [sys.executable, '-c', code],
            capture_output=True, text=True,
            cwd=str(Path(__file__).resolve().parents[3]),
        )
        assert result.returncode == 0, result.stderr
        lines = {line.split(' ', 1)[0]: line for line in result.stdout.splitlines()}
        assert lines['IMPORT'].strip() == 'IMPORT 0 []'
        assert lines['LOOKUP'].strip() == 'LOOKUP True cleanup_h11'

    def test_the_project_registers_its_rules_on_lookup(self):
        assert rule_of('h11') is not None
        assert all(callable(rule) for rule in RULES.values())
