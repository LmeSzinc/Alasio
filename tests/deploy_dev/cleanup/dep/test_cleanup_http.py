"""
Tests for the cleanup rules of the HTTP and network libraries
(alasio/deploy_dev/cleanup/cleanup_http.py):

- certifi, h11, pyzmq: the test suites go, the packages stay;
- chardet: the language model notes go, the package stays;
- the other HTTP libraries: the audit found nothing to remove.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_http import (
    cleanup_certifi, cleanup_chardet, cleanup_charset_normalizer, cleanup_h2, cleanup_h11, cleanup_hpack,
    cleanup_httpcore2, cleanup_httpx2, cleanup_hyperframe, cleanup_idna, cleanup_multidict, cleanup_propcache,
    cleanup_pyjwt, cleanup_pysocks, cleanup_pyzmq, cleanup_requests, cleanup_truststore, cleanup_urllib3, cleanup_yarl,
    cleanup_zerorpc
)
from alasio.testing.filesystem import fs  # noqa: F401

CERTIFI_FILES = (
    'certifi/__init__.py',
    'certifi/cacert.pem',
    'certifi/tests/__init__.py',
    'certifi/tests/test_certify.py',
)

H11_FILES = (
    'h11/__init__.py',
    'h11/_connection.py',
    'h11/tests/__init__.py',
    'h11/tests/helpers.py',
    'h11/tests/test_connection.py',
    'h11/tests/data/test-file',
)

CHARDET_FILES = (
    'chardet/__init__.py',
    'chardet/language_model_notes.md',
)

PYZMQ_FILES = (
    'zmq/__init__.py',
    'zmq/backend/cffi/__init__.py',
    'zmq/backend/cffi/_cdefs.h',
    'zmq/backend/cffi/_verify.c',
    'zmq/utils/zmq_compat.h',
    'zmq/tests/__init__.py',
    'zmq/tests/test_context.py',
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


class TestCleanupCertifi:
    """certifi drops its tests, the certificate bundle stays."""

    def test_removes_the_tests(self):
        tree = make_tree(CERTIFI_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'certifi', '2026.11.20')
        assert sorted(tree) == ['certifi/__init__.py', 'certifi/cacert.pem']
        assert root.missing == []

    def test_older_versions_without_tests_are_a_no_op(self):
        tree = make_tree([path for path in CERTIFI_FILES if not path.startswith('certifi/tests/')])
        root = cleanup_distribution(TreeRoot(tree), 'certifi', '2020.4.5')
        assert sorted(tree) == ['certifi/__init__.py', 'certifi/cacert.pem']
        assert root.missing == []

    def test_reports_the_bundle_anchor(self):
        tree = make_tree(['certifi/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'certifi', '2026.11.20')
        assert root.missing == ['certifi/cacert.pem']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in CERTIFI_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'certifi', '2026.11.20')
        assert not os.path.exists(f'{site}/certifi/tests')
        assert os.path.exists(f'{site}/certifi/cacert.pem')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('certifi') is cleanup_certifi


class TestCleanupH11:
    """h11 drops its tests, the protocol implementation stays."""

    def test_removes_the_tests(self):
        tree = make_tree(H11_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'h11', '0.14.0')
        assert sorted(tree) == ['h11/__init__.py', 'h11/_connection.py']
        assert root.missing == []

    def test_newer_versions_without_tests_are_a_no_op(self):
        tree = make_tree([path for path in H11_FILES if not path.startswith('h11/tests/')])
        root = cleanup_distribution(TreeRoot(tree), 'h11', '0.16.0')
        assert sorted(tree) == ['h11/__init__.py', 'h11/_connection.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['h11/tests/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'h11', '0.14.0')
        assert sorted(tree) == []
        assert root.missing == ['h11/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in H11_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'h11', '0.14.0')
        assert not os.path.exists(f'{site}/h11/tests')
        assert os.path.exists(f'{site}/h11/_connection.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('h11') is cleanup_h11


class TestCleanupChardet:
    """chardet drops the language model notes."""

    def test_removes_the_notes(self):
        tree = make_tree(CHARDET_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'chardet', '6.0.0.post1')
        assert sorted(tree) == ['chardet/__init__.py']
        assert root.missing == []

    def test_versions_without_the_notes_are_a_no_op(self):
        tree = make_tree(['chardet/__init__.py', 'chardet/sbcsgroupprober.py'])
        root = cleanup_distribution(TreeRoot(tree), 'chardet', '3.0.4')
        assert sorted(tree) == ['chardet/__init__.py', 'chardet/sbcsgroupprober.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['chardet/language_model_notes.md'])
        root = cleanup_distribution(TreeRoot(tree), 'chardet', '6.0.0')
        assert sorted(tree) == []
        assert root.missing == ['chardet/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in CHARDET_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'chardet', '6.0.0')
        assert not os.path.exists(f'{site}/chardet/language_model_notes.md')
        assert os.path.exists(f'{site}/chardet/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('chardet') is cleanup_chardet


class TestCleanupPyzmq:
    """pyzmq drops its tests, the bindings and the C inputs of the cffi backend stay."""

    def test_removes_the_tests_and_keeps_the_c_files(self):
        tree = make_tree(PYZMQ_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'pyzmq', '22.3.0')
        assert sorted(tree) == [
            'zmq/__init__.py',
            'zmq/backend/cffi/__init__.py',
            'zmq/backend/cffi/_cdefs.h',
            'zmq/backend/cffi/_verify.c',
            'zmq/utils/zmq_compat.h',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['zmq/tests/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'pyzmq', '27.3.0')
        assert sorted(tree) == []
        assert root.missing == ['zmq/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in PYZMQ_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'pyzmq', '22.3.0')
        assert not os.path.exists(f'{site}/zmq/tests')
        assert os.path.exists(f'{site}/zmq/backend/cffi/_verify.c')
        assert os.path.exists(f'{site}/zmq/backend/cffi/_cdefs.h')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('pyzmq') is cleanup_pyzmq


class TestEmptyRules:
    """The HTTP distributions whose wheels ship nothing to remove keep an empty rule."""

    @pytest.mark.parametrize(
        'name, package, rule',
        [
            ('urllib3', 'urllib3', cleanup_urllib3),
            ('requests', 'requests', cleanup_requests),
            ('httpx2', 'httpx2', cleanup_httpx2),
            ('httpcore2', 'httpcore2', cleanup_httpcore2),
            ('h2', 'h2', cleanup_h2),
            ('hpack', 'hpack', cleanup_hpack),
            ('hyperframe', 'hyperframe', cleanup_hyperframe),
            ('idna', 'idna', cleanup_idna),
            ('charset-normalizer', 'charset_normalizer', cleanup_charset_normalizer),
            ('multidict', 'multidict', cleanup_multidict),
            ('propcache', 'propcache', cleanup_propcache),
            ('yarl', 'yarl', cleanup_yarl),
            ('pysocks', 'socks', cleanup_pysocks),
            ('truststore', 'truststore', cleanup_truststore),
            ('pyjwt', 'jwt', cleanup_pyjwt),
            ('zerorpc', 'zerorpc', cleanup_zerorpc),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, package, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{package}/__init__.py', f'{package}/data.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestHttpNames:
    """The HTTP distributions are registered under their own normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('HTTPX2', cleanup_httpx2),
            ('HTTPCORE2', cleanup_httpcore2),
            ('Charset_Normalizer', cleanup_charset_normalizer),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
