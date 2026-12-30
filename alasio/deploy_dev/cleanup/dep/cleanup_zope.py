"""
The cleanup rules of the zope event and interface libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('zope-event')
def cleanup_zope_event(root, version):
    """
    Remove the test module of zope-event, keep the event dispatcher.

    Tested versions: 4.5.0 ~ 6.2

    - 4.5.0 ~ 6.2 `zope/event/tests.py` ships, not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of zope-event, e.g. '4.5.0'
    """
    # The test module of zope.event, not imported by the package
    (root / 'zope/event/tests.py').file_remove()
    # The anchor: the event dispatcher package
    (root / 'zope/event/__init__.py').must_exist()


@cleanup_rule('zope-interface')
def cleanup_zope_interface(root, version):
    """
    Remove the test suites of zope-interface, keep the interface library.

    Tested versions: 4.7.2 ~ 8.7

    - 4.7.2 ~ 8.7 `zope/interface/tests` and `zope/interface/common/tests`
      ship, not imported by the package
    - 4.7.2 ~ 8.7 `zope/interface/_zope_interface_coptimizations.c` ships in 44
      of the 45 releases of the range, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of zope-interface, e.g. '5.4.0'
    """
    # The test suites of zope.interface and its common interfaces, not
    # imported by the package
    (root / 'zope/interface/tests').folder_rmtree()
    (root / 'zope/interface/common/tests').folder_rmtree()
    # The anchors: the package and the common interfaces subpackage
    (root / 'zope/interface/__init__.py').must_exist()
    (root / 'zope/interface/common/__init__.py').must_exist()
