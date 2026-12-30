"""
The cleanup rules of the ASGI servers and web frameworks.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('starlette')
def cleanup_starlette(root, version):
    """
    Remove nothing of starlette: the wheel ships no file the runtime skips.

    Tested versions: 0.13.1 ~ 1.11.2

    - 0.13.1 ~ 1.11.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('uvicorn')
def cleanup_uvicorn(root, version):
    """
    Remove nothing of uvicorn: the wheel ships no file the runtime skips.

    Tested versions: 0.11.2 ~ 0.58.0

    - 0.11.2 ~ 0.58.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('hypercorn')
def cleanup_hypercorn(root, version):
    """
    Remove nothing of hypercorn: the wheel ships no file the runtime skips.

    Tested versions: 0.9.1 ~ 0.19.1

    - 0.9.1 ~ 0.19.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('asgiref')
def cleanup_asgiref(root, version):
    """
    Remove nothing of asgiref, keep the testing helper the apps import.

    Tested versions: 3.2.4 ~ 3.14.0

    - 3.2.4 ~ 3.14.0 `asgiref/testing.py` ships in every release and is the
      anchor to check after the cleanup
    - 3.2.4 ~ 3.14.0 no tests, docs, stubs or C sources in the wheel
    """
    # The anchor: the testing helper of asgiref has to survive the cleanup
    (root / 'asgiref/testing.py').must_exist()


@cleanup_rule('httptools')
def cleanup_httptools(root, version):
    """
    Remove nothing of httptools: the C and stub candidates stay for now.

    Tested versions: 0.1.0 ~ 0.9.0

    - 0.1.0 ~ 0.6.0 `*.c` sources ship, candidates not enabled
    - 0.6.4 ~ 0.9.0 `*.pyx` / `*.pxd` sources ship, candidates not enabled
    - 0.7.1 ~ 0.9.0 `*.pyi` stubs ship, candidates not enabled
    """


@cleanup_rule('wsproto')
def cleanup_wsproto(root, version):
    """
    Remove nothing of wsproto: the wheel ships no file the runtime skips.

    Tested versions: 1.0.0 ~ 1.3.2

    - 1.0.0 ~ 1.3.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('websockets')
def cleanup_websockets(root, version):
    """
    Remove nothing of websockets: the C and stub candidates stay for now.

    Tested versions: 9.0 ~ 17.4

    - 10.4 ~ 17.4 `*.c` sources of the speedups extension ship, candidates
      not enabled
    - 13.0 ~ 17.4 `*.pyi` stubs ship, candidates not enabled
    - 9.0 ~ 17.4 no tests or docs in the wheel
    """


@cleanup_rule('tornado')
def cleanup_tornado(root, version):
    """
    Remove the tests of tornado, keep the implementation and the test helper.

    Tested versions: 6.0.4 ~ 6.6.2

    - 6.0.4 ~ 6.6.2 `tornado/test` ships in every release, not imported by the
      package (mentions in `tornado/testing.py` and `autoreload.py` are
      docstrings only)
    - 6.4 ~ 6.6.2 `*.pyi` stubs ship, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of tornado, e.g. '6.3.1'
    """
    # The test suite of tornado, not imported by the package
    (root / 'tornado/test').folder_rmtree()
    # The testing helper of tornado has to survive the cleanup
    (root / 'tornado/testing.py').must_exist()


@cleanup_rule('pywebio')
def cleanup_pywebio(root, version):
    """
    Remove nothing of pywebio: the installed package holds no skipped file.

    Tested versions: 0.1.1 ~ 1.8.4

    - 0.1.1 ships a `pywebio/demos` package, a demo candidate not enabled
    - 0.2.0 ~ 1.8.4 only the package modules, no tests, docs or stubs
    """
