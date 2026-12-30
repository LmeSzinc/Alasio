"""
Tests for the cleanup rules of the packaging and installation libraries
(alasio/deploy_dev/cleanup/dep/cleanup_packaging.py):

- pip, setuptools, importlib-metadata: the test suites and docs go, the
  packages stay;
- zipp: the stray news fragment of 3.5.0 goes, the module stays;
- packaging, filelock, wheel: the audit found nothing to remove.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_packaging import (
    cleanup_filelock, cleanup_importlib_metadata, cleanup_packaging, cleanup_pip, cleanup_setuptools, cleanup_wheel,
    cleanup_zipp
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


PIP_FILES = (
    'pip/__init__.py',
    'pip/_internal/cli/main.py',
    'pip/_vendor/colorama/__init__.py',
    'pip/_vendor/colorama/tests/__init__.py',
    'pip/_vendor/colorama/tests/ansi_test.py',
    'pip/_vendor/certifi/__init__.py',
    'pip/_vendor/certifi/tests/__init__.py',
    'pip/_vendor/certifi/tests/test_certify.py',
    'pip/_vendor/platformdirs/__init__.py',
    'pip/_vendor/platformdirs/pytest_plugin.py',
    'pip/_vendor/platformdirs/testing.py',
)

SETUPTOOLS_FILES = (
    'setuptools/__init__.py',
    'setuptools/command/build_ext.py',
    'setuptools/tests/__init__.py',
    'setuptools/tests/test_build_ext.py',
    'setuptools/_distutils/__init__.py',
    'setuptools/_distutils/tests/test_core.py',
    'setuptools/_distutils/compilers/C/__init__.py',
    'setuptools/_distutils/compilers/C/tests/test_unix.py',
    'setuptools/_vendor/importlib_resources/__init__.py',
    'setuptools/_vendor/importlib_resources/tests/test_files.py',
    'pkg_resources/__init__.py',
    'pkg_resources/tests/test_resources.py',
)

IMPORTLIB_METADATA_FILES = (
    'importlib_metadata/__init__.py',
    'importlib_metadata/_adapters.py',
    'importlib_metadata/docs/using.rst',
    'importlib_metadata/docs/index.rst',
    'importlib_metadata/tests/__init__.py',
    'importlib_metadata/tests/test_zip.py',
)


class TestCleanupPip:
    """pip drops the test suites of its vendors, pip stays."""

    def test_removes_the_vendored_tests(self):
        tree = make_tree(PIP_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'pip', '24.1.2')
        assert sorted(tree) == [
            'pip/__init__.py',
            'pip/_internal/cli/main.py',
            'pip/_vendor/certifi/__init__.py',
            'pip/_vendor/colorama/__init__.py',
            'pip/_vendor/platformdirs/__init__.py',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'pip/_vendor/colorama/tests/ansi_test.py',
            'pip/_vendor/certifi/tests/test_certify.py',
            'pip/_vendor/platformdirs/pytest_plugin.py',
            'pip/_vendor/platformdirs/testing.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'pip', '26.3.1')
        assert sorted(tree) == []
        assert root.missing == ['pip/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in PIP_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'pip', '24.1.2')
        assert not os.path.exists(f'{site}/pip/_vendor/colorama/tests')
        assert not os.path.exists(f'{site}/pip/_vendor/certifi/tests')
        assert not os.path.exists(f'{site}/pip/_vendor/platformdirs/pytest_plugin.py')
        assert not os.path.exists(f'{site}/pip/_vendor/platformdirs/testing.py')
        assert os.path.exists(f'{site}/pip/__init__.py')
        assert os.path.exists(f'{site}/pip/_vendor/colorama/__init__.py')
        assert os.path.exists(f'{site}/pip/_vendor/platformdirs/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('pip') is cleanup_pip
        assert rule_of('PIP') is cleanup_pip


class TestCleanupSetuptools:
    """setuptools drops its test suites and those of its vendors."""

    def test_removes_the_tests(self):
        tree = make_tree(SETUPTOOLS_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'setuptools', '67.2.0')
        assert sorted(tree) == [
            'pkg_resources/__init__.py',
            'setuptools/__init__.py',
            'setuptools/_distutils/__init__.py',
            'setuptools/_distutils/compilers/C/__init__.py',
            'setuptools/_vendor/importlib_resources/__init__.py',
            'setuptools/command/build_ext.py',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'setuptools/tests/test_build_ext.py',
            'setuptools/_distutils/tests/test_core.py',
            'setuptools/_distutils/compilers/C/tests/test_unix.py',
            'setuptools/_vendor/importlib_resources/tests/test_files.py',
            'pkg_resources/tests/test_resources.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'setuptools', '83.0.0')
        assert sorted(tree) == []
        assert root.missing == ['setuptools/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in SETUPTOOLS_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'setuptools', '67.2.0')
        for path in ('setuptools/tests', 'setuptools/_distutils/tests',
                     'setuptools/_distutils/compilers/C/tests',
                     'setuptools/_vendor/importlib_resources/tests',
                     'pkg_resources/tests'):
            assert not os.path.exists(f'{site}/{path}')
        assert os.path.exists(f'{site}/setuptools/__init__.py')
        assert os.path.exists(f'{site}/pkg_resources/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('setuptools') is cleanup_setuptools
        assert rule_of('Setuptools') is cleanup_setuptools


class TestCleanupImportlibMetadata:
    """importlib-metadata drops its tests and docs, the library stays."""

    def test_removes_the_tests_and_docs(self):
        tree = make_tree(IMPORTLIB_METADATA_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'importlib-metadata', '2.0.0')
        assert sorted(tree) == [
            'importlib_metadata/__init__.py',
            'importlib_metadata/_adapters.py',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'importlib_metadata/docs/using.rst',
            'importlib_metadata/tests/test_zip.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'importlib-metadata', '2.0.0')
        assert sorted(tree) == []
        assert root.missing == ['importlib_metadata/__init__.py']

    def test_keeps_the_prepare_example(self):
        tree = make_tree([
            'importlib_metadata/__init__.py',
            'prepare/example/setup.py',
            'prepare/example/example/__init__.py',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), 'importlib-metadata', '3.9.0')
        assert sorted(tree) == original
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in IMPORTLIB_METADATA_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'importlib-metadata', '2.0.0')
        assert not os.path.exists(f'{site}/importlib_metadata/tests')
        assert not os.path.exists(f'{site}/importlib_metadata/docs')
        assert os.path.exists(f'{site}/importlib_metadata/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('importlib-metadata') is cleanup_importlib_metadata
        assert rule_of('Importlib_Metadata') is cleanup_importlib_metadata


class TestCleanupZipp:
    """zipp drops the stray news fragment of 3.5.0, the module stays."""

    def test_removes_the_news_fragment_of_the_module_layout(self):
        tree = make_tree([
            'zipp.py',
            'Misc/NEWS.d/next/Library/2021-05-14-16-06-02.bpo-44095.v_pLwY.rst',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'zipp', '3.5.0')
        assert sorted(tree) == ['zipp.py']
        assert root.missing == []

    def test_keeps_the_package_layout(self):
        tree = make_tree(['zipp/__init__.py', 'zipp/glob.py'])
        root = cleanup_distribution(TreeRoot(tree), 'zipp', '4.1.2')
        assert sorted(tree) == ['zipp/__init__.py', 'zipp/glob.py']
        assert root.missing == []

    def test_reports_the_module_anchor_when_missing(self):
        tree = make_tree(['Misc/NEWS.d/next/Library/2021-05-14-16-06-02.bpo-44095.v_pLwY.rst'])
        root = cleanup_distribution(TreeRoot(tree), 'zipp', '3.5.0')
        assert sorted(tree) == []
        assert root.missing == ['zipp.py']

    def test_reports_the_package_anchor_when_missing(self):
        tree = make_tree(['zipp/glob.py'])
        root = cleanup_distribution(TreeRoot(tree), 'zipp', '4.1.2')
        assert sorted(tree) == ['zipp/glob.py']
        assert root.missing == ['zipp/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        fs.create_file(f'{site}/zipp.py', contents=b'')
        fs.create_file(
            f'{site}/Misc/NEWS.d/next/Library/2021-05-14-16-06-02.bpo-44095.v_pLwY.rst', contents=b''
        )
        root = FolderRoot(site)
        cleanup_distribution(root, 'zipp', '3.5.0')
        assert not os.path.exists(f'{site}/Misc/NEWS.d')
        assert os.path.exists(f'{site}/zipp.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('zipp') is cleanup_zipp
        assert rule_of('Zipp') is cleanup_zipp


class TestEmptyRules:
    """The packaging libraries without removable files keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('packaging', cleanup_packaging),
            ('filelock', cleanup_filelock),
            ('wheel', cleanup_wheel),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([
            'packaging/__init__.py', 'packaging/version.py',
            'filelock/__init__.py', 'filelock/_unix.py',
            'wheel/__init__.py', 'wheel/wheelfile.py',
            'other/module.py',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestPackagingNames:
    """The packaging libraries are registered under their normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('Packaging', cleanup_packaging),
            ('FileLock', cleanup_filelock),
            ('Wheel', cleanup_wheel),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
