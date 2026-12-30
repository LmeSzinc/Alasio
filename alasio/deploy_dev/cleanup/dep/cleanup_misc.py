"""
The cleanup rules of the miscellaneous utility and data libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('future')
def cleanup_future(root, version):
    """
    Remove the bundles of tests of future, keep the backports.

    Tested versions: 0.18.0 ~ 1.0.0

    - 0.18.0 and 1.0.0 the wheels ship `future/tests`, `future/backports/test`
      and `future/moves/test`, none imported by the package
    - 0.18.2 the installed version of the reference releases ships as sdist
      only: `future/backports/test` and `future/moves/test`, no `future/tests`

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of future, e.g. '0.18.2'
    """
    # The tests of the backports and moves helpers, not imported by the
    # package (the certificate data of the ssl tests ships with them)
    (root / 'future/backports/test').folder_rmtree()
    (root / 'future/moves/test').folder_rmtree()
    # The tests of the package included by the wheels
    (root / 'future/tests').folder_rmtree()
    # The anchor: the package of future
    (root / 'future/__init__.py').must_exist()


@cleanup_rule('psutil')
def cleanup_psutil(root, version):
    """
    Remove the test suite of psutil, keep the process utilities.

    Tested versions: 5.7.0 ~ 7.2.2

    - 5.7.0 ~ 7.1.3 `psutil/tests` ships, not imported by the package
    - 7.2.0 ~ 7.2.2 no `psutil/tests` in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of psutil, e.g. '7.2.2'
    """
    # The test suite of psutil, not imported by the package
    (root / 'psutil/tests').folder_rmtree()
    # The anchor: the package of psutil
    (root / 'psutil/__init__.py').must_exist()


@cleanup_rule('pycryptodome')
def cleanup_pycryptodome(root, version):
    """
    Remove the self-test suite of pycryptodome, keep the cryptographic library.

    Tested versions: 3.9.6 ~ 4.8.1

    - 3.9.6 ~ 4.8.1 `Crypto/SelfTest` ships, not imported by the library
    - 3.9.6 ~ 3.24.1 `*.pyi` stubs ship, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of pycryptodome, e.g. '3.20.0'
    """
    # The self-test suite of pycryptodome, not imported by the algorithms
    (root / 'Crypto/SelfTest').folder_rmtree()
    # The anchor: the package of pycryptodome
    (root / 'Crypto/__init__.py').must_exist()


@cleanup_rule('retry')
def cleanup_retry(root, version):
    """
    Remove the test suite of retry, keep the decorator library.

    Tested versions: 0.9.2

    - 0.9.2 `retry/tests` ships, not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of retry, e.g. '0.9.2'
    """
    # The test suite of retry, not imported by the package
    (root / 'retry/tests').folder_rmtree()
    # The anchor: the package of retry
    (root / 'retry/__init__.py').must_exist()


@cleanup_rule('sqlite-bro')
def cleanup_sqlite_bro(root, version):
    """
    Remove the test suite of sqlite-bro, keep the SQLite browser.

    Tested versions: 0.9.2 ~ 1.3.2

    - 0.9.2 ~ 1.3.2 `sqlite_bro/tests` ships, not imported by the application

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of sqlite-bro, e.g. '0.12.2'
    """
    # The test suite of sqlite-bro, not imported by the application
    (root / 'sqlite_bro/tests').folder_rmtree()
    # The anchor: the package of sqlite-bro
    (root / 'sqlite_bro/__init__.py').must_exist()


@cleanup_rule('winpython')
def cleanup_winpython(root, version):
    """
    Remove the tests of the vendored qtpy in winpython, keep the tool.

    Tested versions: 2.2.20191222 ~ 6.1.20230227

    - 2.2.20191222 the installed version of the reference releases ships
      `winpython/_vendor/qtpy` without its tests
    - 6.1.20230227 `winpython/_vendor/qtpy/tests` ships, not imported by the
      winpython tool
    - PyPI has no wheel for winpython, both versions are verified from the
      installed trees of the reference releases

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of winpython, e.g. '6.1.20230227'
    """
    # The tests of the vendored qtpy, not imported by the winpython tool
    (root / 'winpython/_vendor/qtpy/tests').folder_rmtree()
    # The anchor: the package of winpython
    (root / 'winpython/__init__.py').must_exist()


@cleanup_rule('annotated-types')
def cleanup_annotated_types(root, version):
    """
    Remove the test data module of annotated-types, keep the types.

    Tested versions: 0.1.0 ~ 0.9.0

    - 0.2.0 ~ 0.9.0 `annotated_types/test_cases.py` ships, test data not
      imported by the package
    - 0.1.0 no `annotated_types/test_cases.py` in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of annotated-types, e.g. '0.5.0'
    """
    # The test case module of annotated-types, not imported by the package
    (root / 'annotated_types/test_cases.py').file_remove()
    # The anchor: the package of annotated-types
    (root / 'annotated_types/__init__.py').must_exist()


@cleanup_rule('attrs')
def cleanup_attrs(root, version):
    """
    Remove nothing of attrs: the stub candidates stay for now.

    Tested versions: 20.1.0 ~ 26.1.0

    - 20.1.0 ~ 26.1.0 `*.pyi` stubs of `attr` and `attrs` ship in every
      release, candidates not enabled
    - 20.1.0 ~ 26.1.0 no tests, docs or C sources in the wheel
    """


@cleanup_rule('cached-property')
def cleanup_cached_property(root, version):
    """
    Remove nothing of cached-property: the wheel ships the single module only.

    Tested versions: 1.5.2 ~ 2.0.1

    - 1.5.2 ~ 2.0.1 the wheel ships `cached_property.py` only, no tests,
      docs, stubs or C sources
    """


@cleanup_rule('cffi')
def cleanup_cffi(root, version):
    """
    Remove nothing of cffi: the C headers are read when building modules.

    Tested versions: 1.14.0 ~ 2.1.1

    - 1.14.0 ~ 2.1.1 `cffi/*.h` headers ship, the recompiler reads them when
      building extension modules, kept
    - 1.14.0 ~ 2.1.1 no tests, docs or stubs in the wheel
    """


@cleanup_rule('cigam')
def cleanup_cigam(root, version):
    """
    Remove nothing of cigam: the wheel ships no file the runtime skips.

    Tested versions: 0.0.3

    - 0.0.3 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('decorator')
def cleanup_decorator(root, version):
    """
    Remove nothing of decorator: the stub candidates stay for now.

    Tested versions: 4.4.2 ~ 5.3.2

    - 5.3.0 ~ 5.3.2 `*.pyi` stubs ship, candidates not enabled
    - 4.4.2 ~ 5.3.2 no tests or docs in the wheel
    """


@cleanup_rule('deprecated')
def cleanup_deprecated(root, version):
    """
    Remove nothing of deprecated: the wheel ships no file the runtime skips.

    Tested versions: 1.2.8 ~ 3.0.1

    - 1.2.8 ~ 3.0.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('deprecation')
def cleanup_deprecation(root, version):
    """
    Remove nothing of deprecation: the wheel ships the single module only.

    Tested versions: 2.1.0

    - 2.1.0 the wheel ships `deprecation.py` only, no tests, docs, stubs or
      C sources
    """


@cleanup_rule('graphviz')
def cleanup_graphviz(root, version):
    """
    Remove the pytest plugin of graphviz, keep the package.

    Tested versions: 0.8.4 ~ 0.21

    - 0.18 ~ 0.18.2 `graphviz/conftest.py` ships, a pytest plugin importing
      pytest, not imported by the package
    - 0.8.4 ~ 0.21 no tests, stubs or C sources in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of graphviz, e.g. '0.18.2'
    """
    # The pytest plugin of graphviz, loaded by pytest only
    (root / 'graphviz/conftest.py').file_remove()
    # The anchor: the package of graphviz
    (root / 'graphviz/__init__.py').must_exist()


@cleanup_rule('msvc-runtime')
def cleanup_msvc_runtime(root, version):
    """
    Remove nothing of msvc-runtime: the wheel ships the runtime DLLs only.

    Tested versions: 14.25.28508 ~ 14.51.36231

    - 14.25.28508 ~ 14.51.36231 the wheel ships the MSVC runtime DLLs under
      its `.data` folder and the `msvc_runtime` extension only, no tests, docs,
      stubs or C sources
    """


@cleanup_rule('onepush')
def cleanup_onepush(root, version):
    """
    Remove nothing of onepush: the wheel ships no file the runtime skips.

    Tested versions: 1.0.0 ~ 1.12.0

    - 1.0.0 ~ 1.12.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('portalocker')
def cleanup_portalocker(root, version):
    """
    Remove the test suites and build leftovers of portalocker, keep the library.

    Tested versions: 1.6.0 ~ 4.5.0

    - 1.6.0 ~ 1.7.0 `portalocker_tests` and a second copy of the tests in the
      top-level `tests` folder ship, both test suites, not imported by
      portalocker
    - 2.8.0 ~ 2.8.1 build leftovers ship at the top level: `dist/portalocker-*.py`
      and the Sphinx `docs/` theme files
    - 1.8.0 ~ 4.5.0 no tests or build leftovers in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of portalocker, e.g. '2.3.2'
    """
    # The test suite portalocker_tests of 1.6.0 and 1.7.0, not imported by
    # the library
    (root / 'portalocker_tests').folder_rmtree()
    # The second copy of the tests in the shared top-level tests folder of
    # 1.6.0 and 1.7.0: the files of portalocker only, another distribution
    # sharing the folder keeps its own files
    tests = root / 'tests'
    (tests / '__init__.py').file_remove()
    (tests / 'conftest.py').file_remove()
    (tests / 'temporary_file_lock.py').file_remove()
    (tests / 'test_combined.py').file_remove()
    (tests / 'tests.py').file_remove()
    # Drop the top-level tests folder when those files were its only content
    if tests.exists() and not tests.iter_files(recursive=True):
        tests.folder_rmtree()
    # The frozen copies of the portalocker module left in dist/ by 2.8.0 and
    # 2.8.1, build leftovers of the packaging
    (root / 'dist/portalocker-2.7.0.py').file_remove()
    (root / 'dist/portalocker-2.8.0.py').file_remove()
    # The Sphinx documentation theme of 2.8.0 and 2.8.1, read when building
    # the documentation only
    (root / 'docs/conf.py').file_remove()
    (root / 'docs/_theme/flask_theme_support.py').file_remove()
    # Drop the leftover folders when those files were their only content:
    # another distribution may share the top-level names
    dist = root / 'dist'
    if dist.exists() and not dist.iter_files(recursive=True):
        dist.folder_rmtree()
    docs = root / 'docs'
    if docs.exists() and not docs.iter_files(recursive=True):
        docs.folder_rmtree()
    # The anchor: the package of portalocker
    (root / 'portalocker/__init__.py').must_exist()


@cleanup_rule('pycparser')
def cleanup_pycparser(root, version):
    """
    Remove nothing of pycparser: the C AST config is runtime data.

    Tested versions: 2.20 ~ 3.12

    - 2.20 ~ 3.12 `pycparser/_c_ast.cfg` ships and is read by `c_ast.py` at
      import, kept
    - 2.20 ~ 3.12 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('pynput')
def cleanup_pynput(root, version):
    """
    Remove nothing of pynput: the wheel ships no file the runtime skips.

    Tested versions: 1.6.4 ~ 1.8.2

    - 1.6.4 ~ 1.8.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('pypresence')
def cleanup_pypresence(root, version):
    """
    Remove nothing of pypresence: the wheel ships no file the runtime skips.

    Tested versions: 4.1.0 ~ 4.6.2

    - 4.1.0 ~ 4.6.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('python-dateutil')
def cleanup_python_dateutil(root, version):
    """
    Remove nothing of python-dateutil: the timezone archive is runtime data.

    Tested versions: 2.8.2 ~ 4.0.0

    - 2.8.2 ~ 4.0.0 `dateutil/zoneinfo/dateutil-zoneinfo.tar.gz` ships and is
      read for the timezone database, kept
    - 2.8.2 ~ 4.0.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('retrying')
def cleanup_retrying(root, version):
    """
    Remove nothing of retrying: the wheel ships the single module only.

    Tested versions: 1.3.4 ~ 1.4.2

    - 1.3.4 ~ 1.4.2 the wheel ships `retrying.py` only, no tests, docs, stubs
      or C sources
    """


@cleanup_rule('six')
def cleanup_six(root, version):
    """
    Remove nothing of six: the wheel ships the single module only.

    Tested versions: 1.14.0 ~ 1.17.0

    - 1.14.0 ~ 1.17.0 the wheel ships `six.py` only, no tests, docs, stubs or
      C sources
    """


@cleanup_rule('sortedcontainers')
def cleanup_sortedcontainers(root, version):
    """
    Remove nothing of sortedcontainers: the wheel ships no skipped file.

    Tested versions: 2.2.0 ~ 2.4.0

    - 2.2.0 ~ 2.4.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('typing-extensions')
def cleanup_typing_extensions(root, version):
    """
    Remove nothing of typing-extensions: the wheel ships the single module only.

    Tested versions: 3.7.4.2 ~ 4.16.0

    - 3.7.4.2 ~ 4.16.0 the wheel ships `typing_extensions.py` only, no tests,
      docs, stubs or C sources
    """


@cleanup_rule('watchgod')
def cleanup_watchgod(root, version):
    """
    Remove nothing of watchgod: the stub candidate stays for now.

    Tested versions: 0.6 ~ 0.10a1

    - 0.10a1 `watchgod/_rust_notify.pyi` ships, candidate not enabled
    - 0.6 ~ 0.10a1 no tests or docs in the wheel
    """


@cleanup_rule('whichcraft')
def cleanup_whichcraft(root, version):
    """
    Remove nothing of whichcraft: the wheel ships the single module only.

    Tested versions: 0.6.1

    - 0.6.1 the wheel ships `whichcraft.py` only, no tests, docs, stubs or C
      sources
    """


@cleanup_rule('wrapt')
def cleanup_wrapt(root, version):
    """
    Remove nothing of wrapt: the C and stub candidates stay for now.

    Tested versions: 1.13.0 ~ 2.6.0.dev1

    - 2.0.0rc3 ~ 2.6.0.dev1 `wrapt/_wrappers.c` ships, candidates not enabled
    - 2.0.0rc3 ~ 2.6.0.dev1 `*.pyi` stubs of `wrapt` and `wrapt-stubs`
      ship, candidates not enabled
    - 1.13.0 ~ 2.6.0.dev1 no tests or docs in the wheel
    """
