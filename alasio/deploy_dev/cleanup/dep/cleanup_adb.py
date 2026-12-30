"""
The cleanup rules of the Android device connection and package libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('adbutils')
def cleanup_adbutils(root, version):
    """
    Remove nothing of adbutils: the wheel ships no file the runtime skips.

    Tested versions: 0.7.3 ~ 2.12.0

    - 0.7.3 ~ 2.12.0 the wheel ships the `adbutils` package, the adb binaries
      in `adbutils/binaries` and `py.typed` only, no tests, stubs or C sources
    - 0.7.3 ~ 2.12.0 `adbutils/binaries/README.md` is the only document and
      is removed by the generic document rule
    """


@cleanup_rule('uiautomator2')
def cleanup_uiautomator2(root, version):
    """
    Remove the archived legacy modules of uiautomator2, keep the runtime.

    Tested versions: 2.16.2 ~ 3.16.1

    - 2.16.2 ~ 3.0.8 `uiautomator2/ext-archived` ships the old aircv and ocr
      helpers, no module of the package imports it
    - 3.0.9 ~ 3.1.2 `uiautomator2/_archived` ships the old aircv, ocr, init,
      messagebox, webview and widget modules, no module imports it
    - 3.2.0 ~ 3.16.1 upstream drops both folders, the rule is a no-op
    - 2.16.12 ~ 3.16.1 `uiautomator2/assets` ships the apk, jar and agent
      pushed to the device and stays, uiautomator2 needs them at runtime
    - the README files of `ext` and the archived folders are removed by the
      generic document rule

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of uiautomator2, e.g. '2.16.17'
    """
    # The archived legacy helpers of 2.16.2 ~ 3.0.8, unreferenced by the
    # package, upstream drops the folder in 3.2.0
    (root / 'uiautomator2/ext-archived').folder_rmtree()
    # The archived legacy helpers of 3.0.9 ~ 3.1.2, unreferenced by the
    # package, upstream drops the folder in 3.2.0
    (root / 'uiautomator2/_archived').folder_rmtree()
    # The anchor: the package of uiautomator2
    (root / 'uiautomator2/__init__.py').must_exist()


@cleanup_rule('apkutils2')
def cleanup_apkutils2(root, version):
    """
    Remove nothing of apkutils2: the installed package ships no skipped file.

    Tested versions: 1.0.0

    - 1.0.0 ships as sdist only, PyPI has no wheel; the installed package of
      the reference releases holds the `apkutils2` modules only, no tests,
      docs, stubs or C sources
    """


@cleanup_rule('uiautomator2cache')
def cleanup_uiautomator2cache(root, version):
    """
    Remove nothing of uiautomator2cache: the cache is runtime data.

    Tested versions: 0.3.0 ~ 0.3.1

    - 0.3.0 ~ 0.3.1 the wheel ships `uiautomator2cache/cache` with the
      atx-agent, minicap and apk caches; uiautomator2 pushes them to the
      device, removing them forces a download from the network
    """
