"""
The cleanup rules of the logging and terminal output libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('coloredlogs')
def cleanup_coloredlogs(root, version):
    """
    Remove the test module of coloredlogs, keep the logging integration.

    Tested versions: 11.0 ~ 15.0.2

    - 11.0 ~ 15.0.2 `coloredlogs/tests.py` ships in every release, a test
      module not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of coloredlogs, e.g. '15.0.1'
    """
    # The test module of coloredlogs, not imported by the package
    (root / 'coloredlogs/tests.py').file_remove()
    # The anchor: the package of the colored formatter
    (root / 'coloredlogs/__init__.py').must_exist()


@cleanup_rule('logzero')
def cleanup_logzero(root, version):
    """
    Remove nothing of logzero: the wheel ships no file the runtime skips.

    Tested versions: 1.6.0 ~ 1.7.0

    - 1.6.0 ~ 1.7.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('colorama')
def cleanup_colorama(root, version):
    """
    Remove the tests of colorama, keep the terminal color handling.

    Tested versions: 0.4.4 ~ 0.4.6rc1

    - 0.4.4 ~ 0.4.5 no `colorama/tests` in the wheel
    - 0.4.6 ~ 0.4.6rc1 `colorama/tests` ships, not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of colorama, e.g. '0.4.6'
    """
    # The test suite of colorama, not imported by the package
    (root / 'colorama/tests').folder_rmtree()
    # The anchor: the package of the color handling
    (root / 'colorama/__init__.py').must_exist()


@cleanup_rule('rich')
def cleanup_rich(root, version):
    """
    Remove nothing of rich: the wheel ships no file the runtime skips.

    Tested versions: 0.3.0 ~ 15.0.0

    - 0.3.0 ~ 15.0.0 no tests, docs, stubs or C sources in the wheel
    """
