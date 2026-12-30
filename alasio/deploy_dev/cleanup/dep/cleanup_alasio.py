"""
The cleanup rules of the distributions the project maintains itself.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('alasio')
def cleanup_alasio(root, version):
    """
    Remove nothing of alasio: the package and its testing helpers are kept.

    Tested versions: 2.0.9

    - 2.0.9 the wheel ships the `alasio` package only, no tests, docs, stubs
      or C sources
    - 2.0.9 `alasio/backend/topic/golden_test.py` imports
      `alasio.testing.project` and `alasio.testing.preview.parse_unittest` at
      runtime, the testing helpers are part of the shipped toolkit and stay
    - 2.0.9 the other modules under `alasio/testing` are the test toolkit of
      the project, candidates not enabled
    """


@cleanup_rule('alas-webapp')
def cleanup_alas_webapp(root, version):
    """
    Remove nothing of alas-webapp: the wheel ships the web assets only.

    Tested versions: 0.3.7

    - 0.3.7 the wheel ships `alas_webapp/__init__.py`,
      `alas_webapp/__version__.py` and `alas_webapp/app.asar` only
    - 0.3.7 `alas_webapp/app.asar` is the web bundle the client loads at
      runtime, kept
    """


@cleanup_rule('srcmap')
def cleanup_srcmap(root, version):
    """
    Remove nothing of srcmap: the wheel ships the map assets only.

    Tested versions: 3.1.20250304

    - 3.1.20250304 the wheel ships `srcmap/__init__.py`, `srcmap/__version__.py`
      and the png maps under `srcmap/direction` and `srcmap/position`
    - 3.1.20250304 the map images are read at runtime, kept
    """
