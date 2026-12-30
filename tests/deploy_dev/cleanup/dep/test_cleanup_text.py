"""
Tests for the cleanup rules of the text processing, CLI and parsing libraries
(alasio/deploy_dev/cleanup/dep/cleanup_text.py).
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_text import (
    cleanup_click, cleanup_commonmark, cleanup_humanfriendly, cleanup_inflection, cleanup_jellyfish, cleanup_lxml,
    cleanup_markdown_it_py, cleanup_mdurl, cleanup_prettytable, cleanup_progress, cleanup_py, cleanup_pygments,
    cleanup_pyparsing, cleanup_pyreadline3, cleanup_tqdm, cleanup_ua_parser, cleanup_user_agents, cleanup_wcwidth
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


DELETIONS = [
    (
        'commonmark', cleanup_commonmark,
        ['commonmark/__init__.py', 'commonmark/main.py',
         'commonmark/tests/__init__.py', 'commonmark/tests/unit_tests.py'],
        ['commonmark/tests'], ['commonmark/__init__.py', 'commonmark/main.py'],
        'commonmark/__init__.py',
    ),
    (
        'humanfriendly', cleanup_humanfriendly,
        ['humanfriendly/__init__.py', 'humanfriendly/testing.py', 'humanfriendly/tests.py'],
        ['humanfriendly/tests.py'], ['humanfriendly/__init__.py', 'humanfriendly/testing.py'],
        'humanfriendly/testing.py',
    ),
    (
        'py', cleanup_py,
        ['py/__init__.py', 'py/_path.py', 'py/test.py'],
        ['py/test.py'], ['py/__init__.py', 'py/_path.py'],
        'py/__init__.py',
    ),
    (
        'pyreadline3', cleanup_pyreadline3,
        ['pyreadline3/__init__.py', 'pyreadline3/readline.py',
         'pyreadline3/test/__init__.py', 'pyreadline3/test/test_emacs.py'],
        ['pyreadline3/test'], ['pyreadline3/__init__.py', 'pyreadline3/readline.py'],
        'pyreadline3/__init__.py',
    ),
    (
        'ua-parser', cleanup_ua_parser,
        ['ua_parser/__init__.py', 'ua_parser/user_agent_parser.py', 'ua_parser/user_agent_parser_test.py'],
        ['ua_parser/user_agent_parser_test.py'], ['ua_parser/__init__.py', 'ua_parser/user_agent_parser.py'],
        'ua_parser/__init__.py',
    ),
    (
        'user-agents', cleanup_user_agents,
        ['user_agents/__init__.py', 'user_agents/tests.py'],
        ['user_agents/tests.py'], ['user_agents/__init__.py'],
        'user_agents/__init__.py',
    ),
    (
        'wcwidth', cleanup_wcwidth,
        ['wcwidth/__init__.py', 'wcwidth/wcwidth.py',
         'wcwidth/tests/__init__.py', 'wcwidth/tests/test_core.py'],
        ['wcwidth/tests'], ['wcwidth/__init__.py', 'wcwidth/wcwidth.py'],
        'wcwidth/__init__.py',
    ),
    (
        'jellyfish', cleanup_jellyfish,
        ['jellyfish/__init__.py', 'jellyfish/_jellyfish.py', 'jellyfish/test.py'],
        ['jellyfish/test.py'], ['jellyfish/__init__.py', 'jellyfish/_jellyfish.py'],
        'jellyfish/__init__.py',
    ),
    (
        'lxml', cleanup_lxml,
        ['lxml/__init__.py', 'lxml/etree.pyd', 'lxml/doctestcompare.py',
         'lxml/tests/__init__.py', 'lxml/tests/test_etree.py'],
        ['lxml/tests'], ['lxml/__init__.py', 'lxml/etree.pyd', 'lxml/doctestcompare.py'],
        'lxml/__init__.py',
    ),
]


class TestCleanupTextDeletions:
    """The text libraries drop their test suites, their packages stay."""

    @pytest.mark.parametrize('name, rule, files, removed, survivors, anchor', DELETIONS)
    def test_removes_the_tests(self, name, rule, files, removed, survivors, anchor):
        assert rule_of(name) is rule
        tree = make_tree(files)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == sorted(survivors)
        assert root.missing == []

    @pytest.mark.parametrize('name, rule, files, removed, survivors, anchor', DELETIONS)
    def test_reports_the_anchor_when_missing(self, name, rule, files, removed, survivors, anchor):
        tree = make_tree([
            path for path in files
            if any(path == prefix or path.startswith(prefix + '/') for prefix in removed)
        ])
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == []
        assert root.missing == [anchor]

    @pytest.mark.parametrize('name, rule, files, removed, survivors, anchor', DELETIONS)
    def test_cleans_a_folder(self, name, rule, files, removed, survivors, anchor, fs):
        site = f'{fs.root_dir.path}/site'
        for path in files:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, name, '1.0')
        for path in removed:
            assert not os.path.exists(f'{site}/{path}')
        for path in survivors:
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []


class TestCleanupTextAnchors:
    """The text libraries without removals still anchor the runtime helpers."""

    @pytest.mark.parametrize(
        'name, file, rule',
        [
            ('click', 'click/testing.py', cleanup_click),
            ('pygments', 'pygments/lexers/testing.py', cleanup_pygments),
            ('pyparsing', 'pyparsing/testing.py', cleanup_pyparsing),
        ],
    )
    def test_keeps_the_anchor(self, name, file, rule):
        assert rule_of(name) is rule
        tree = make_tree(['placeholder/data.py', file])
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == sorted(['placeholder/data.py', file])
        assert root.missing == []

    @pytest.mark.parametrize(
        'name, file, rule',
        [
            ('click', 'click/testing.py', cleanup_click),
            ('pygments', 'pygments/lexers/testing.py', cleanup_pygments),
            ('pyparsing', 'pyparsing/testing.py', cleanup_pyparsing),
        ],
    )
    def test_reports_the_missing_anchor(self, name, file, rule):
        tree = make_tree([file.split('/', 1)[0] + '/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert root.missing == [file]

    def test_pyparsing_2_single_module_has_no_anchor(self):
        tree = make_tree(['pyparsing.py'])
        root = cleanup_distribution(TreeRoot(tree), 'pyparsing', '2.4.7')
        assert sorted(tree) == ['pyparsing.py']
        assert root.missing == []


class TestEmptyRules:
    """The text libraries whose wheels ship nothing to remove keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('inflection', cleanup_inflection),
            ('markdown-it-py', cleanup_markdown_it_py),
            ('mdurl', cleanup_mdurl),
            ('prettytable', cleanup_prettytable),
            ('progress', cleanup_progress),
            ('tqdm', cleanup_tqdm),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{name}/__init__.py', f'{name}/data.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestTextNames:
    """The text distributions are registered under their own normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('CommonMark', cleanup_commonmark),
            ('Ua_Parser', cleanup_ua_parser),
            ('User.Agents', cleanup_user_agents),
            ('Markdown_It_Py', cleanup_markdown_it_py),
            ('PyReadline3', cleanup_pyreadline3),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
