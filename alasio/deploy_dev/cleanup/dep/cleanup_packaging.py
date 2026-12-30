"""
The cleanup rules of the packaging and installation libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('pip')
def cleanup_pip(root, version):
    """
    Remove the test suites vendored in pip, keep pip and its vendors.

    Tested versions: 19.3.1 ~ 26.3.1

    - 23.0 ~ 24.1b1 `pip/_vendor/colorama/tests` ships, not imported by pip
    - 26.2.2 ~ 26.3.1 `pip/_vendor/certifi/tests` ships, not imported by pip
    - 26.3 ~ 26.3.1 the vendored platformdirs ships `testing.py` and
      `pytest_plugin.py`, the plugin is not imported by pip and both files are
      dead

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of pip, e.g. '24.1.2'
    """
    # The tests of the vendored colorama, no module of pip imports them
    (root / 'pip/_vendor/colorama/tests').folder_rmtree()
    # The tests of the vendored certifi, no module of pip imports them
    (root / 'pip/_vendor/certifi/tests').folder_rmtree()
    # The pytest plugin of the vendored platformdirs and the testing helper
    # it imports: nothing of pip imports the plugin
    (root / 'pip/_vendor/platformdirs/pytest_plugin.py').file_remove()
    # The testing helper of the vendored platformdirs, imported by the dead
    # pytest plugin only
    (root / 'pip/_vendor/platformdirs/testing.py').file_remove()
    # The anchor: the package of pip
    (root / 'pip/__init__.py').must_exist()


@cleanup_rule('setuptools')
def cleanup_setuptools(root, version):
    """
    Remove the test suites of setuptools and its vendors, keep the build tools.

    Tested versions: 42.0.2 ~ 84.2.1

    - 51.1.0 ~ 83.0.0 `setuptools/tests` and `setuptools/_distutils/tests` ship
    - 51.1.0 ~ 81.0.0 `pkg_resources/tests` ships
    - 71.0.1 ~ 75.3.4 `setuptools/_vendor/importlib_resources/tests` ships
    - 75.9.0 ~ 83.0.0 `setuptools/_distutils/compilers/C/tests` ships
    - 69.0.0 ~ 84.2.1 `*.pyi` stubs ship, candidates not enabled
    - 82.0.0 the distribution drops `pkg_resources`, the rule is a no-op there

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of setuptools, e.g. '67.2.0'
    """
    # The tests of setuptools, not imported by the build tools
    (root / 'setuptools/tests').folder_rmtree()
    # The tests of the vendored distutils and its C compiler helpers
    (root / 'setuptools/_distutils/tests').folder_rmtree()
    (root / 'setuptools/_distutils/compilers/C/tests').folder_rmtree()
    # The tests of the vendored importlib_resources
    (root / 'setuptools/_vendor/importlib_resources/tests').folder_rmtree()
    # The tests of pkg_resources, the package is gone since 82.0.0
    (root / 'pkg_resources/tests').folder_rmtree()
    # The anchor: the package of setuptools
    (root / 'setuptools/__init__.py').must_exist()


@cleanup_rule('packaging')
def cleanup_packaging(root, version):
    """
    Remove nothing of packaging: the wheel ships no file the runtime skips.

    Tested versions: 20.0 ~ 26.4

    - 20.0 ~ 26.4 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('filelock')
def cleanup_filelock(root, version):
    """
    Remove nothing of filelock: the wheel ships no file the runtime skips.

    Tested versions: 3.1.0 ~ 4.7.0

    - 3.1.0 ~ 4.7.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('importlib-metadata')
def cleanup_importlib_metadata(root, version):
    """
    Remove the tests and docs of importlib-metadata, keep the library.

    Tested versions: 1.4.0 ~ 10.2.0

    - 1.4.0 ~ 2.0.0 `importlib_metadata/tests` and `importlib_metadata/docs`
      ship, not imported by the package
    - 3.8.0 ~ 3.9.0 an example folder `prepare/` ships at the top level,
      candidates not enabled
    - 2.1.0 ~ 10.2.0 no tests or docs in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of importlib-metadata, e.g. '4.8.1'
    """
    # The tests of importlib-metadata, not imported by the package
    (root / 'importlib_metadata/tests').folder_rmtree()
    # The documentation of importlib-metadata shipped as package data
    (root / 'importlib_metadata/docs').folder_rmtree()
    # The anchor: the package of importlib-metadata
    (root / 'importlib_metadata/__init__.py').must_exist()


@cleanup_rule('wheel')
def cleanup_wheel(root, version):
    """
    Remove nothing of wheel: the wheel ships no file the runtime skips.

    Tested versions: 0.33.6 ~ 0.48.0

    - 0.33.6 ~ 0.48.0 no tests, stubs or C sources in the wheel; the license
      files of the vendored packaging are removed by the generic document
      rule
    """


@cleanup_rule('zipp')
def cleanup_zipp(root, version):
    """
    Remove the stray news fragment of zipp 3.5.0, keep the module.

    Tested versions: 1.0.0 ~ 4.1.2

    - 1.0.0 ~ 3.9.1 the wheel ships the single `zipp.py` module
    - 3.10.0 ~ 4.1.2 the wheel ships the `zipp` package
    - 3.5.0 the wheel ships the CPython news fragment
      `Misc/NEWS.d/next/Library/2021-05-14-16-06-02.bpo-44095.v_pLwY.rst`
      at the top level, not read at runtime

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of zipp, e.g. '3.6.0'
    """
    # The news fragment only the wheel of 3.5.0 leaves in the top-level Misc
    # folder, outside the package and read by nothing
    (root / 'Misc/NEWS.d').folder_rmtree()
    # The anchors: the single module before 3.10.0 and the package after it
    if (root / 'zipp').exists():
        (root / 'zipp/__init__.py').must_exist()
    else:
        (root / 'zipp.py').must_exist()
