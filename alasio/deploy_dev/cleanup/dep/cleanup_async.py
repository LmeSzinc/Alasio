"""
The cleanup rules of the asynchronous and coroutine foundation libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('anyio')
def cleanup_anyio(root, version):
    """
    Remove nothing of anyio: the wheel ships no file the runtime skips.

    Tested versions: 1.2.2 ~ 4.17.0

    - 1.2.2 ~ 4.17.0 no tests, docs, stubs or C sources in the wheel
    - `anyio/_core/_testing.py` is imported by anyio 3.x and stays
    """


@cleanup_rule('sniffio')
def cleanup_sniffio(root, version):
    """
    Remove the tests of sniffio, keep the anyio/trio detection.

    Tested versions: 1.2.0 ~ 1.3.1

    - 1.2.0 ~ 1.3.1 `sniffio/_tests` ships in every release, not imported by
      the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of sniffio, e.g. '1.3.1'
    """
    # The test suite of sniffio, not imported by the package
    (root / 'sniffio/_tests').folder_rmtree()
    # The anchor: the package of the detection
    (root / 'sniffio/__init__.py').must_exist()


@cleanup_rule('trio')
def cleanup_trio(root, version):
    """
    Remove the tests of trio, keep the implementation and the testing helpers.

    Tested versions: 0.14.0 ~ 0.35.0

    - 0.14.0 ~ 0.22.0 `trio/tests` and `trio/_core/tests` ship
    - 0.22.1 ~ 0.35.0 `trio/_tests` and `trio/_core/_tests` ship (with
      `type_tests` since 0.23.2)
    - 0.14.0 ~ 0.35.0 `trio/testing` ships in every release and stays: the
      runtime never imports the tests, the testing helpers are imported by
      user test suites

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of trio, e.g. '0.35.0'
    """
    # The test suites of the older layout, not imported by the package
    (root / 'trio/tests').folder_rmtree()
    (root / 'trio/_core/tests').folder_rmtree()
    # The test suites of the current layout, not imported by the package
    (root / 'trio/_tests').folder_rmtree()
    (root / 'trio/_core/_tests').folder_rmtree()
    # The testing helpers of trio have to survive the cleanup
    (root / 'trio/testing/__init__.py').must_exist()


@cleanup_rule('outcome')
def cleanup_outcome(root, version):
    """
    Remove nothing of outcome: the wheel ships no file the runtime skips.

    Tested versions: 1.1.0 ~ 1.3.0.post0

    - 1.1.0 ~ 1.3.0.post0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('priority')
def cleanup_priority(root, version):
    """
    Remove nothing of priority: the wheel ships no file the runtime skips.

    Tested versions: 2.0.0

    - 2.0.0 the only release of the range (the 1.x releases predate 2020), no
      tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('taskgroup')
def cleanup_taskgroup(root, version):
    """
    Remove nothing of taskgroup: the wheel ships no file the runtime skips.

    Tested versions: 0.1.0 ~ 0.2.2

    - 0.1.0 ~ 0.2.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('exceptiongroup')
def cleanup_exceptiongroup(root, version):
    """
    Remove nothing of exceptiongroup: the wheel ships no file the runtime skips.

    Tested versions: 1.0.0 ~ 1.3.2

    - 1.0.0 ~ 1.3.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('async-generator')
def cleanup_async_generator(root, version):
    """
    Remove the tests of async-generator, keep the generator wrapper.

    Tested versions: 1.10

    - 1.10 the only release of the range, `async_generator/_tests` ships, not
      imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of async-generator, e.g. '1.10'
    """
    # The test suite of async-generator, not imported by the package
    (root / 'async_generator/_tests').folder_rmtree()
    # The anchor: the package of the wrapper
    (root / 'async_generator/__init__.py').must_exist()


@cleanup_rule('gevent')
def cleanup_gevent(root, version):
    """
    Remove the tests of gevent, keep the hub and the testing helpers.

    Tested versions: 1.5a3 ~ 26.9.0

    - 1.5a3 ~ 26.9.0 `gevent/tests` ships in every release, not imported by
      the package
    - 1.5a3 ~ 26.9.0 `gevent/testing` ships in every release and stays; its
      `monkey_test.py` imports `gevent.tests.lock_tests` since 26.9.0, while
      `gevent/testing/__init__.py` does not import `monkey_test`
    - 1.5a3 only ships C sources and pyx/pxd files, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of gevent, e.g. '21.12.0'
    """
    # The test suite of gevent, not imported by the package
    (root / 'gevent/tests').folder_rmtree()
    # The testing helpers of gevent have to survive the cleanup
    (root / 'gevent/testing/__init__.py').must_exist()


@cleanup_rule('greenlet')
def cleanup_greenlet(root, version):
    """
    Remove the tests of greenlet, keep the compiled extension.

    Tested versions: 0.4.15 ~ 3.5.6

    - 0.4.15 ~ 0.4.17 ship only the top-level compiled extension, no package
      directory and no tests
    - 1.0a1 ~ 3.5.6 `greenlet/tests` ships (including test C extensions), not
      imported by the package
    - 1.0a1 ~ 3.5.6 C/C++ sources and headers of the extension ship,
      candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of greenlet, e.g. '3.5.6'
    """
    # The test suite of greenlet, not imported by the package
    (root / 'greenlet/tests').folder_rmtree()
