"""
Tests for the cleanup rules of the Android device connection and package
libraries (alasio/deploy_dev/cleanup/dep/cleanup_adb.py):

- uiautomator2: the archived legacy modules go, the package and its assets
  stay;
- adbutils, apkutils2, uiautomator2cache: the audit found nothing to remove,
  the cache of uiautomator2cache is runtime data.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_adb import (
    cleanup_adbutils, cleanup_apkutils2, cleanup_uiautomator2, cleanup_uiautomator2cache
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


UIAUTOMATOR2_FILES = (
    'uiautomator2/__init__.py',
    'uiautomator2/_selector.py',
    'uiautomator2/assets/u2.apk',
    'uiautomator2/assets/u2.jar',
    'uiautomator2/ext/htmlreport/assets/index.html',
    'uiautomator2/ext-archived/aircv/__init__.py',
    'uiautomator2/ext-archived/ocr/baiduOCR.py',
    'uiautomator2/_archived/aircv/__init__.py',
    'uiautomator2/_archived/init.py',
    'uiautomator2/_archived/webview.py',
)


class TestCleanupUiautomator2:
    """uiautomator2 drops the archived legacy modules, the assets stay."""

    def test_removes_the_archived_folders(self):
        tree = make_tree(UIAUTOMATOR2_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'uiautomator2', '2.16.17')
        assert sorted(tree) == [
            'uiautomator2/__init__.py',
            'uiautomator2/_selector.py',
            'uiautomator2/assets/u2.apk',
            'uiautomator2/assets/u2.jar',
            'uiautomator2/ext/htmlreport/assets/index.html',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'uiautomator2/ext-archived/ocr/baiduOCR.py',
            'uiautomator2/_archived/webview.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'uiautomator2', '3.1.2')
        assert sorted(tree) == []
        assert root.missing == ['uiautomator2/__init__.py']

    def test_a_wheel_without_the_archived_folders_is_untouched(self):
        tree = make_tree([
            'uiautomator2/__init__.py',
            'uiautomator2/assets/u2.apk',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), 'uiautomator2', '3.16.1')
        assert sorted(tree) == original
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in UIAUTOMATOR2_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'uiautomator2', '2.16.17')
        assert not os.path.exists(f'{site}/uiautomator2/ext-archived')
        assert not os.path.exists(f'{site}/uiautomator2/_archived')
        assert os.path.exists(f'{site}/uiautomator2/__init__.py')
        assert os.path.exists(f'{site}/uiautomator2/assets/u2.apk')
        assert os.path.exists(f'{site}/uiautomator2/assets/u2.jar')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('uiautomator2') is cleanup_uiautomator2
        assert rule_of('UIAutomator2') is cleanup_uiautomator2


class TestEmptyRules:
    """The audited Android libraries without removable files keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('adbutils', cleanup_adbutils),
            ('apkutils2', cleanup_apkutils2),
            ('uiautomator2cache', cleanup_uiautomator2cache),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([
            'adbutils/__init__.py', 'adbutils/binaries/adb.exe',
            'apkutils2/__init__.py', 'apkutils2/apkfile.py', 'apkutils2/gui/__main__.py',
            'uiautomator2cache/__init__.py',
            'uiautomator2cache/cache/minicap-3d0b86b17d/minicap',
            'other/module.py',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestAdbNames:
    """The Android libraries are registered under their normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('ADButils', cleanup_adbutils),
            ('APKUtils2', cleanup_apkutils2),
            ('Uiautomator2Cache', cleanup_uiautomator2cache),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
