"""
Tests for the cleanup rules of the distributions the project maintains itself
(alasio/deploy_dev/cleanup/dep/cleanup_alasio.py).
"""
import pytest

from alasio.deploy_dev.cleanup import TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_alasio import cleanup_alas_webapp, cleanup_alasio, cleanup_srcmap


def make_tree(files):
    """
    Build the install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


PROJECT_FILES = (
    'alasio/__init__.py',
    'alasio/backend/__init__.py',
    'alasio/backend/topic/golden_test.py',
    'alasio/testing/project.py',
    'alasio/testing/preview/__init__.py',
    'alasio/testing/preview/parse_unittest.py',
    'alasio/testing/screenshot.py',
    'alasio/testing/filesystem/__init__.py',
    'alas_webapp/__init__.py',
    'alas_webapp/__version__.py',
    'alas_webapp/app.asar',
    'srcmap/__init__.py',
    'srcmap/__version__.py',
    'srcmap/direction/Arrow.png',
    'srcmap/position/Herta/Herta_BaseZone.png',
    'other/module.py',
)


class TestEmptyRules:
    """The project distributions keep their package and runtime assets."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('alasio', cleanup_alasio),
            ('alas-webapp', cleanup_alas_webapp),
            ('srcmap', cleanup_srcmap),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree(PROJECT_FILES)
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestProjectNames:
    """The project distributions are registered under their normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('ALASIO', cleanup_alasio),
            ('Alas_Webapp', cleanup_alas_webapp),
            ('alas.webapp', cleanup_alas_webapp),
            ('SrcMap', cleanup_srcmap),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
