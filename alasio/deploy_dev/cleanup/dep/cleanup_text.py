"""
The cleanup rules of the text processing, CLI and parsing libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('commonmark')
def cleanup_commonmark(root, version):
    """
    Remove the tests of commonmark, keep the markdown parser.

    Tested versions: 0.9.1 ~ 0.9.2

    - 0.9.1 ~ 0.9.2 `commonmark/tests` ships, not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of commonmark, e.g. '0.9.2'
    """
    # The test suite of commonmark, not imported by the package
    (root / 'commonmark/tests').folder_rmtree()
    # The anchor: the package of the parser
    (root / 'commonmark/__init__.py').must_exist()


@cleanup_rule('humanfriendly')
def cleanup_humanfriendly(root, version):
    """
    Remove the test module of humanfriendly, keep the testing helper.

    Tested versions: 5.0 ~ 10.1

    - 5.0 ~ 10.1 `humanfriendly/tests.py` ships, not imported by the package
    - 5.0 ~ 10.1 `humanfriendly/testing.py` ships in every release and stays

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of humanfriendly, e.g. '10.1'
    """
    # The test module of humanfriendly, not imported by the package
    (root / 'humanfriendly/tests.py').file_remove()
    # The testing helper of humanfriendly has to survive the cleanup
    (root / 'humanfriendly/testing.py').must_exist()


@cleanup_rule('py')
def cleanup_py(root, version):
    """
    Remove the test helper of py, keep the library.

    Tested versions: 1.8.2 ~ 1.11.0

    - 1.8.2 ~ 1.11.0 `py/test.py` ships, not imported by the package
    - 1.9.0 ~ 1.11.0 `*.pyi` stubs ship, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of py, e.g. '1.11.0'
    """
    # The test helper of py, not imported by the package
    (root / 'py/test.py').file_remove()
    # The anchor: the package of py
    (root / 'py/__init__.py').must_exist()


@cleanup_rule('pygments')
def cleanup_pygments(root, version):
    """
    Remove nothing of pygments, keep the lexer registered as testing.

    Tested versions: 2.6.0 ~ 2.21.1

    - 2.6.0 ~ 2.21.1 `pygments/lexers/testing.py` is the gherkin/TAP lexer
      registered by `pygments/lexers/_mapping.py` and has to survive
    - 2.6.0 ~ 2.21.1 no tests, docs, stubs or C sources in the wheel
    """
    # The anchor: the lexer module imported by the lexer mapping
    (root / 'pygments/lexers/testing.py').must_exist()


@cleanup_rule('pyparsing')
def cleanup_pyparsing(root, version):
    """
    Remove nothing of pyparsing, keep the testing helper of the 3.x layout.

    Tested versions: 2.4.7 ~ 3.3.4rc1

    - 2.4.7 ships the single `pyparsing.py` module and no testing helper
    - 3.0.0b1 ~ 3.3.4rc1 ship the package and `pyparsing/testing.py`, which
      has to survive the cleanup
    """
    # The 3.x layout: the testing helper has to survive the cleanup, the
    # 2.4.7 layout is a single module without helper
    if (root / 'pyparsing').exists():
        (root / 'pyparsing/testing.py').must_exist()


@cleanup_rule('pyreadline3')
def cleanup_pyreadline3(root, version):
    """
    Remove the tests of pyreadline3, keep the readline implementation.

    Tested versions: 3.0 ~ 5.0.5

    - 3.0 ~ 3.5.0 `pyreadline3/test` ships (9 releases), not imported by the
      package
    - 3.6.0 ~ 5.0.5 no `pyreadline3/test` in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of pyreadline3, e.g. '3.5.0'
    """
    # The test suite of pyreadline3, not imported by the package
    (root / 'pyreadline3/test').folder_rmtree()
    # The anchor: the package of the readline implementation
    (root / 'pyreadline3/__init__.py').must_exist()


@cleanup_rule('ua-parser')
def cleanup_ua_parser(root, version):
    """
    Remove the test of ua-parser, keep the user agent parser.

    Tested versions: 0.9.0 ~ 1.0.2

    - 0.9.0 ~ 0.18.0 `ua_parser/user_agent_parser_test.py` ships
    - 1.0.0 ~ 1.0.2 ship no test module

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of ua-parser, e.g. '0.16.1'
    """
    # The test module of ua-parser, not imported by the package
    (root / 'ua_parser/user_agent_parser_test.py').file_remove()
    # The anchor: the package of the parser
    (root / 'ua_parser/__init__.py').must_exist()


@cleanup_rule('user-agents')
def cleanup_user_agents(root, version):
    """
    Remove the tests of user-agents, keep the agent generator.

    Tested versions: 2.1 ~ 2.2.0

    - 2.1 ~ 2.2.0 `user_agents/tests.py` ships, not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of user-agents, e.g. '2.2.0'
    """
    # The test module of user-agents, not imported by the package
    (root / 'user_agents/tests.py').file_remove()
    # The anchor: the package of the generator
    (root / 'user_agents/__init__.py').must_exist()


@cleanup_rule('wcwidth')
def cleanup_wcwidth(root, version):
    """
    Remove the tests of wcwidth, keep the width tables.

    Tested versions: 0.1.8 ~ 0.9.6

    - 0.1.8 ~ 0.2.7 `wcwidth/tests` ships (8 releases), not imported by the
      package
    - 0.2.11 ~ 0.9.6 `*.pyi` stubs ship (8 releases), candidates not enabled
    """
    # The test suite of wcwidth, not imported by the package
    (root / 'wcwidth/tests').folder_rmtree()
    # The anchor: the package of the width tables
    (root / 'wcwidth/__init__.py').must_exist()


@cleanup_rule('click')
def cleanup_click(root, version):
    """
    Remove nothing of click, keep the testing helper.

    Tested versions: 7.1 ~ 8.5.1

    - 7.1 ~ 8.5.1 `click/testing.py` ships in every release and has to
      survive the cleanup
    - 7.1 ~ 8.5.1 no tests, docs, stubs or C sources in the wheel
    """
    # The anchor: the testing helper of click has to survive the cleanup
    (root / 'click/testing.py').must_exist()


@cleanup_rule('inflection')
def cleanup_inflection(root, version):
    """
    Remove nothing of inflection: the wheel ships no file the runtime skips.

    Tested versions: 0.4.0 ~ 0.6.1

    - 0.4.0 ~ 0.6.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('jellyfish')
def cleanup_jellyfish(root, version):
    """
    Remove the test module of jellyfish, keep the string similarity library.

    Tested versions: 0.8.0 ~ 1.3.0

    - 0.8.0 ~ 0.10.0 `jellyfish/test.py` ships (9 releases), not imported by
      the package
    - 0.8.4 ~ 1.3.0 `*.pyi` stubs ship, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of jellyfish, e.g. '0.10.0'
    """
    # The test module of jellyfish, not imported by the package
    (root / 'jellyfish/test.py').file_remove()
    # The anchor: the package of the similarity algorithms
    (root / 'jellyfish/__init__.py').must_exist()


@cleanup_rule('lxml')
def cleanup_lxml(root, version):
    """
    Remove the tests of lxml, keep the parser and the doctest helpers.

    Tested versions: 4.4.3 ~ 7.0.0b1

    - 7.0.0a2 ~ 7.0.0b1 `lxml/tests` ships, not imported by the package
    - 4.4.3 ~ 7.0.0b1 `doctestcompare.py`, `usedoctest.py` and
      `html/usedoctest.py` are doctest helpers shipped on purpose and stay
    - 4.4.3 ~ 7.0.0b1 `.h` headers ship, candidates not enabled; the Cython
      `.pyx` / `.pxd` / `.pxi` sources go with the generic rules

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of lxml, e.g. '6.2.1'
    """
    # The test package of the 7.0 pre-releases, not imported by the package
    (root / 'lxml/tests').folder_rmtree()
    # The anchor: the package of the parser
    (root / 'lxml/__init__.py').must_exist()


@cleanup_rule('markdown-it-py')
def cleanup_markdown_it_py(root, version):
    """
    Remove nothing of markdown-it-py: its top-level tests are not removed.

    Tested versions: 0.1.0 ~ 4.4.0

    - 0.1.0 ~ 0.4.5 ship a top-level `tests/` folder (16 releases), a candidate
      not enabled (the top-level name is shared with other distributions)
    - 0.5.0 ~ 4.4.0 ship no tests, docs, stubs or C sources
    """


@cleanup_rule('mdurl')
def cleanup_mdurl(root, version):
    """
    Remove nothing of mdurl: the wheel ships no file the runtime skips.

    Tested versions: 0.1.0 ~ 0.1.2

    - 0.1.0 ~ 0.1.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('prettytable')
def cleanup_prettytable(root, version):
    """
    Remove nothing of prettytable: the wheel ships no file the runtime skips.

    Tested versions: 1.0.0 ~ 3.19.0

    - 1.0.0 ~ 3.19.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('progress')
def cleanup_progress(root, version):
    """
    Remove nothing of progress: the wheel ships no file the runtime skips.

    Tested versions: 1.6.1

    - 1.6.1 the only wheel release (1.6 ships as an sdist), no tests, docs,
      stubs or C sources
    """


@cleanup_rule('tqdm')
def cleanup_tqdm(root, version):
    """
    Remove nothing of tqdm: its top-level examples folder stays for now.

    Tested versions: 4.41.1 ~ 4.70.2

    - 4.65.1 ships a top-level `examples/` folder, a candidate not enabled
    - 4.41.1 ~ 4.70.2 no tests, docs, stubs or C sources in the wheel
    """
