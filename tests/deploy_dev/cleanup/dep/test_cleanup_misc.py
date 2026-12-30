"""
Tests for the cleanup rules of the miscellaneous utility and data libraries
(alasio/deploy_dev/cleanup/dep/cleanup_misc.py): the test suites, test data
and build leftovers of future, psutil, pycryptodome, retry, sqlite-bro,
winpython, annotated-types, graphviz and portalocker go; the other libraries
were audited and keep empty rules.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_misc import (
    cleanup_annotated_types, cleanup_attrs, cleanup_cached_property, cleanup_cffi, cleanup_cigam, cleanup_decorator,
    cleanup_deprecated, cleanup_deprecation, cleanup_future, cleanup_graphviz, cleanup_msvc_runtime, cleanup_onepush,
    cleanup_portalocker, cleanup_psutil, cleanup_pycparser, cleanup_pycryptodome, cleanup_pynput, cleanup_pypresence,
    cleanup_python_dateutil, cleanup_retry, cleanup_retrying, cleanup_six, cleanup_sortedcontainers, cleanup_sqlite_bro,
    cleanup_typing_extensions, cleanup_watchgod, cleanup_whichcraft, cleanup_winpython, cleanup_wrapt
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
        'future', cleanup_future, '0.18.2',
        ['future/__init__.py', 'future/standard_library/__init__.py',
         'future/tests/__init__.py', 'future/tests/base.py',
         'future/backports/__init__.py', 'future/backports/ssl.py',
         'future/backports/test/__init__.py', 'future/backports/test/ssl_servers.py',
         'future/backports/test/badcert.pem',
         'future/moves/__init__.py', 'future/moves/http.py',
         'future/moves/test/__init__.py', 'future/moves/test/support.py'],
        ['future/tests', 'future/backports/test', 'future/moves/test'],
        ['future/__init__.py', 'future/standard_library/__init__.py',
         'future/backports/__init__.py', 'future/backports/ssl.py',
         'future/moves/__init__.py', 'future/moves/http.py'],
        ['future/__init__.py'],
    ),
    (
        'psutil', cleanup_psutil, '5.9.3',
        ['psutil/__init__.py', 'psutil/_pslinux.py',
         'psutil/tests/__init__.py', 'psutil/tests/test_linux.py'],
        ['psutil/tests'],
        ['psutil/__init__.py', 'psutil/_pslinux.py'],
        ['psutil/__init__.py'],
    ),
    (
        'pycryptodome', cleanup_pycryptodome, '3.20.0',
        ['Crypto/__init__.py', 'Crypto/Cipher/__init__.py', 'Crypto/Cipher/AES.py',
         'Crypto/SelfTest/__init__.py', 'Crypto/SelfTest/Cipher/test_AES.py',
         'Crypto/SelfTest/Cipher/test_vectors/AES/README.txt'],
        ['Crypto/SelfTest'],
        ['Crypto/__init__.py', 'Crypto/Cipher/__init__.py', 'Crypto/Cipher/AES.py'],
        ['Crypto/__init__.py'],
    ),
    (
        'retry', cleanup_retry, '0.9.2',
        ['retry/__init__.py', 'retry/api.py', 'retry/tests/__init__.py', 'retry/tests/test_retry.py'],
        ['retry/tests'],
        ['retry/__init__.py', 'retry/api.py'],
        ['retry/__init__.py'],
    ),
    (
        'sqlite-bro', cleanup_sqlite_bro, '0.12.2',
        ['sqlite_bro/__init__.py', 'sqlite_bro/__main__.py',
         'sqlite_bro/tests/__init__.py', 'sqlite_bro/tests/test_util.py'],
        ['sqlite_bro/tests'],
        ['sqlite_bro/__init__.py', 'sqlite_bro/__main__.py'],
        ['sqlite_bro/__init__.py'],
    ),
    (
        'winpython', cleanup_winpython, '6.1.20230227',
        ['winpython/__init__.py', 'winpython/wppm.py',
         'winpython/_vendor/qtpy/__init__.py',
         'winpython/_vendor/qtpy/tests/__init__.py',
         'winpython/_vendor/qtpy/tests/test_qt3danimation.py'],
        ['winpython/_vendor/qtpy/tests'],
        ['winpython/__init__.py', 'winpython/wppm.py', 'winpython/_vendor/qtpy/__init__.py'],
        ['winpython/__init__.py'],
    ),
    (
        'annotated-types', cleanup_annotated_types, '0.5.0',
        ['annotated_types/__init__.py', 'annotated_types/py.typed', 'annotated_types/test_cases.py'],
        ['annotated_types/test_cases.py'],
        ['annotated_types/__init__.py', 'annotated_types/py.typed'],
        ['annotated_types/__init__.py'],
    ),
    (
        'graphviz', cleanup_graphviz, '0.18.2',
        ['graphviz/__init__.py', 'graphviz/base.py', 'graphviz/copying.py', 'graphviz/conftest.py'],
        ['graphviz/conftest.py'],
        ['graphviz/__init__.py', 'graphviz/base.py', 'graphviz/copying.py'],
        ['graphviz/__init__.py'],
    ),
]


class TestCleanupMiscDeletions:
    """The audited utilities drop their tests and test data, the packages stay."""

    @pytest.mark.parametrize('name, rule, version, files, removed, survivors, anchors', DELETIONS)
    def test_removes_the_deleted_paths(self, name, rule, version, files, removed, survivors, anchors):
        assert rule_of(name) is rule
        tree = make_tree(files)
        root = cleanup_distribution(TreeRoot(tree), name, version)
        assert sorted(tree) == sorted(survivors)
        assert root.missing == []

    @pytest.mark.parametrize('name, rule, version, files, removed, survivors, anchors', DELETIONS)
    def test_reports_the_anchors_when_missing(self, name, rule, version, files, removed, survivors, anchors):
        tree = make_tree([
            path for path in files
            if any(path == prefix or path.startswith(prefix + '/') for prefix in removed)
        ])
        root = cleanup_distribution(TreeRoot(tree), name, version)
        assert sorted(tree) == []
        assert root.missing == anchors

    @pytest.mark.parametrize('name, rule, version, files, removed, survivors, anchors', DELETIONS)
    def test_cleans_a_folder(self, name, rule, version, files, removed, survivors, anchors, fs):
        site = f'{fs.root_dir.path}/site'
        for path in files:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, name, version)
        for path in removed:
            assert not os.path.exists(f'{site}/{path}')
        for path in survivors:
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []


PORTALOCKER_FILES = (
    'portalocker/__init__.py',
    'portalocker/utils.py',
    'portalocker_tests/__init__.py',
    'portalocker_tests/conftest.py',
    'portalocker_tests/temporary_file_lock.py',
    'portalocker_tests/test_combined.py',
    'portalocker_tests/tests.py',
    'tests/__init__.py',
    'tests/conftest.py',
    'tests/temporary_file_lock.py',
    'tests/test_combined.py',
    'tests/tests.py',
    'tests/other_dist/test_other.py',
    'dist/portalocker-2.7.0.py',
    'docs/conf.py',
    'docs/_theme/flask_theme_support.py',
)


class TestCleanupPortalocker:
    """portalocker drops its duplicate tests and build leftovers."""

    def test_removes_its_tests_and_leaves_another_tests_folder(self):
        tree = make_tree(PORTALOCKER_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'portalocker', '1.7.0')
        assert sorted(tree) == [
            'portalocker/__init__.py',
            'portalocker/utils.py',
            'tests/other_dist/test_other.py',
        ]
        assert root.missing == []

    def test_removes_the_empty_leftover_folders(self):
        tree = make_tree([
            'portalocker/__init__.py',
            'portalocker_tests/__init__.py',
            'tests/__init__.py',
            'tests/test_combined.py',
            'dist/portalocker-2.7.0.py',
            'dist/portalocker-2.8.0.py',
            'docs/conf.py',
            'docs/_theme/flask_theme_support.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'portalocker', '2.8.1')
        assert sorted(tree) == ['portalocker/__init__.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'portalocker_tests/tests.py',
            'tests/tests.py',
            'dist/portalocker-2.7.0.py',
            'docs/conf.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'portalocker', '2.8.1')
        assert sorted(tree) == []
        assert root.missing == ['portalocker/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in PORTALOCKER_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'portalocker', '2.8.1')
        assert not os.path.exists(f'{site}/portalocker_tests')
        for path in ('tests/__init__.py', 'tests/conftest.py', 'tests/temporary_file_lock.py',
                     'tests/test_combined.py', 'tests/tests.py'):
            assert not os.path.exists(f'{site}/{path}')
        assert os.path.exists(f'{site}/tests/other_dist/test_other.py')
        assert not os.path.exists(f'{site}/dist')
        assert not os.path.exists(f'{site}/docs')
        assert os.path.exists(f'{site}/portalocker/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('portalocker') is cleanup_portalocker


class TestEmptyRules:
    """The audited libraries without removable files keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('attrs', cleanup_attrs),
            ('cached-property', cleanup_cached_property),
            ('cffi', cleanup_cffi),
            ('cigam', cleanup_cigam),
            ('decorator', cleanup_decorator),
            ('deprecated', cleanup_deprecated),
            ('deprecation', cleanup_deprecation),
            ('msvc-runtime', cleanup_msvc_runtime),
            ('onepush', cleanup_onepush),
            ('pycparser', cleanup_pycparser),
            ('pynput', cleanup_pynput),
            ('pypresence', cleanup_pypresence),
            ('python-dateutil', cleanup_python_dateutil),
            ('retrying', cleanup_retrying),
            ('six', cleanup_six),
            ('sortedcontainers', cleanup_sortedcontainers),
            ('typing-extensions', cleanup_typing_extensions),
            ('watchgod', cleanup_watchgod),
            ('whichcraft', cleanup_whichcraft),
            ('wrapt', cleanup_wrapt),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([
            'attr/__init__.py', 'attr/__init__.pyi',
            'attrs/__init__.py',
            'cached_property.py',
            'cffi/__init__.py', 'cffi/_cffi_include.h',
            'cigam/__init__.py',
            'decorator/__init__.py', 'decorator/__init__.pyi',
            'deprecated/__init__.py',
            'deprecation.py',
            'msvc_runtime.cp38-win_amd64.pyd',
            'onepush/__init__.py',
            'pycparser/__init__.py', 'pycparser/_c_ast.cfg',
            'pynput/__init__.py',
            'pypresence/__init__.py',
            'dateutil/__init__.py', 'dateutil/zoneinfo/dateutil-zoneinfo.tar.gz',
            'retrying.py',
            'six.py',
            'sortedcontainers/__init__.py',
            'typing_extensions.py',
            'watchgod/__init__.py', 'watchgod/_rust_notify.pyi',
            'whichcraft.py',
            'wrapt/__init__.py', 'wrapt/_wrappers.c', 'wrapt-stubs/__init__.pyi',
            'other/module.py',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestMiscNames:
    """The misc distributions are registered under their normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('Annotated_Types', cleanup_annotated_types),
            ('SQLite_Bro', cleanup_sqlite_bro),
            ('Python_Dateutil', cleanup_python_dateutil),
            ('Typing_Extensions', cleanup_typing_extensions),
            ('Cached_Property', cleanup_cached_property),
            ('Msvc_Runtime', cleanup_msvc_runtime),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
