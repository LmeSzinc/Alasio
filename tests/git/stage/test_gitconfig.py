import pytest

from alasio.ext.path.atomic import atomic_read_text, atomic_write
from alasio.git.stage.gitconfig import GitConfig
from alasio.testing.filesystem import fs  # noqa: F401

CONFIG_FILE = '/repo/.git/config'

FULL_CONFIG = """\
# repository config
[core]
\trepositoryformatversion = 0
\tfilemode = false
\tbare = false
\tlogallrefupdates = true
[remote "origin"]
\turl = https://github.com/Author/Repo.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
[remote "mirror"]
\turl = https://example.com/a%20b.git
\tpromisor
[branch "master"]
\tremote = origin
\tmerge = refs/heads/master
[submodule "lib"]
\turl = ../lib.git
"""

FULL_CONFIG_PARSED = {
    'core': {
        'repositoryformatversion': '0',
        'filemode': 'false',
        'bare': 'false',
        'logallrefupdates': 'true',
    },
    'remote "origin"': {
        'url': 'https://github.com/Author/Repo.git',
        'fetch': '+refs/heads/*:refs/remotes/origin/*',
    },
    'remote "mirror"': {
        'url': 'https://example.com/a%20b.git',
        'promisor': None,
    },
    'branch "master"': {
        'remote': 'origin',
        'merge': 'refs/heads/master',
    },
    'submodule "lib"': {
        'url': '../lib.git',
    },
}


class TestFormatValue:
    @pytest.mark.parametrize('value, expected', [
        (True, 'true'),
        (False, 'false'),
        (None, None),
        (9, '9'),
        (0, '0'),
        ('origin', 'origin'),
        ('', ''),
    ])
    def test_value(self, value, expected):
        """Booleans, None and other values are converted to config values."""
        assert GitConfig.format_value(value) == expected


class TestNewParser:
    def test_key_case_is_preserved(self):
        """Option names keep their case instead of being lowercased."""
        parser = GitConfig.new_parser()
        parser.read_string('[core]\n\tautoCRLF = true\n')
        assert dict(parser['core']) == {'autoCRLF': 'true'}

    def test_no_interpolation(self):
        """A percent sign in a value is read literally."""
        parser = GitConfig.new_parser()
        parser.read_string('[remote "origin"]\n\turl = https://example.com/a%20b.git\n')
        assert dict(parser['remote "origin"']) == {
            'url': 'https://example.com/a%20b.git',
        }

    def test_duplicate_sections_are_merged(self):
        """The same section may appear twice, a later key wins."""
        parser = GitConfig.new_parser()
        parser.read_string("""\
[remote "origin"]
\turl = https://example.com/old.git
[remote "origin"]
\turl = https://example.com/new.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
""")
        assert dict(parser['remote "origin"']) == {
            'url': 'https://example.com/new.git',
            'fetch': '+refs/heads/*:refs/remotes/origin/*',
        }

    def test_key_without_value(self):
        """A bare key has no value, a valid git config syntax."""
        parser = GitConfig.new_parser()
        parser.read_string('[remote "origin"]\n\tpromisor\n')
        assert dict(parser['remote "origin"']) == {'promisor': None}


class TestRead:
    def test_missing_file(self, fs):
        """A missing file is an empty config."""
        config = GitConfig(CONFIG_FILE)
        assert config.read() == {}
        assert config.config == {}
        assert config.config_origin == {}

    def test_empty_file(self, fs):
        """An empty file is an empty config."""
        fs.create_file(CONFIG_FILE, contents='')
        config = GitConfig(CONFIG_FILE)
        assert config.read() == {}
        assert config.config == {}
        assert config.config_origin == {}

    def test_full_config(self, fs):
        """Sections, subsections, comments and bare keys are parsed."""
        fs.create_file(CONFIG_FILE, contents=FULL_CONFIG)
        config = GitConfig(CONFIG_FILE)
        assert config.read() == FULL_CONFIG_PARSED
        assert config.config == FULL_CONFIG_PARSED
        assert config.config_origin == FULL_CONFIG_PARSED

    def test_duplicate_sections(self, fs):
        """Duplicate sections are merged when read from the file."""
        fs.create_file(CONFIG_FILE, contents="""\
[remote "origin"]
\turl = https://example.com/old.git
[remote "origin"]
\turl = https://example.com/new.git
""")
        config = GitConfig(CONFIG_FILE)
        assert config.read() == {
            'remote "origin"': {'url': 'https://example.com/new.git'},
        }

    def test_key_case_is_preserved(self, fs):
        """Option names keep their case when read from the file."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tautoCRLF = true\n')
        config = GitConfig(CONFIG_FILE)
        assert config.read() == {'core': {'autoCRLF': 'true'}}

    def test_invalid_content(self, fs):
        """A file that cannot be parsed is an empty config."""
        fs.create_file(CONFIG_FILE, contents='not a git config\n')
        config = GitConfig(CONFIG_FILE)
        assert config.read() == {}
        assert config.config == {}
        assert config.config_origin == {}

    def test_config_origin_is_a_snapshot(self, fs):
        """Mutating the parsed config does not change the origin snapshot."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.set('core', 'bare', True)
        assert config.config == {'core': {'bare': 'true'}}
        assert config.config_origin == {'core': {'bare': 'false'}}


class TestWrite:
    def test_unchanged_does_not_write(self, fs):
        """A config that was not changed leaves the file untouched."""
        fs.create_file(CONFIG_FILE, contents=FULL_CONFIG)
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.write()
        assert atomic_read_text(CONFIG_FILE) == FULL_CONFIG

    def test_write_serializes_changes(self, fs):
        """A changed config is serialized in configparser format."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.set('core', 'autocrlf', True)
        config.write()
        assert atomic_read_text(CONFIG_FILE) == """\
[core]
bare = false
autocrlf = true

"""

    def test_write_new_config(self, fs):
        """A config that was never read can be written from scratch."""
        config = GitConfig(CONFIG_FILE)
        config.set('core', 'autocrlf', True)
        config.write()
        assert atomic_read_text(CONFIG_FILE) == """\
[core]
autocrlf = true

"""

    def test_write_after_write_skips_unchanged(self, fs):
        """The written config becomes the new origin snapshot."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.set('core', 'bare', True)
        config.write()
        assert atomic_read_text(CONFIG_FILE) == '[core]\nbare = true\n\n'
        atomic_write(CONFIG_FILE, 'external change')
        config.write()
        assert atomic_read_text(CONFIG_FILE) == 'external change'

    def test_valueless_key_roundtrips(self, fs):
        """A bare key keeps being bare after a write and a read."""
        fs.create_file(CONFIG_FILE, contents="""\
[remote "origin"]
\turl = https://example.com/repo.git
\tpromisor
""")
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.set('remote "origin"', 'url', 'https://example.com/new.git')
        config.write()
        assert atomic_read_text(CONFIG_FILE) == """\
[remote "origin"]
url = https://example.com/new.git
promisor

"""
        reloaded = GitConfig(CONFIG_FILE)
        assert reloaded.read() == {
            'remote "origin"': {
                'url': 'https://example.com/new.git',
                'promisor': None,
            },
        }

    def test_write_all_sections(self, fs):
        """Every section, subsection and key is written back."""
        fs.create_file(CONFIG_FILE, contents=FULL_CONFIG)
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.set('core', 'compression', 9)
        config.write()
        reloaded = GitConfig(CONFIG_FILE)
        expected = dict(FULL_CONFIG_PARSED)
        expected['core'] = {**expected['core'], 'compression': '9'}
        assert reloaded.read() == expected

    def test_write_normalizes_values_in_memory(self, fs):
        """A non-string assigned to the dict is written and kept normalized."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.config['core']['compression'] = 9
        config.config['core']['autocrlf'] = True
        config.config['core']['promisor'] = None
        config.write()
        assert atomic_read_text(CONFIG_FILE) == """\
[core]
bare = false
compression = 9
autocrlf = true
promisor

"""
        expected = {
            'core': {
                'bare': 'false',
                'compression': '9',
                'autocrlf': 'true',
                'promisor': None,
            },
        }
        assert config.config == expected
        assert config.config_origin == expected

    def test_int_value_matching_origin_does_not_write(self, fs):
        """An int equal to the stored string needs no write after normalization."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tcompression = 9\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.config['core']['compression'] = 9
        config.write()
        assert atomic_read_text(CONFIG_FILE) == '[core]\n\tcompression = 9\n'
        assert config.config == {'core': {'compression': '9'}}


class TestSet:
    @pytest.mark.parametrize('value, expected', [
        (True, 'true'),
        (False, 'false'),
        (None, None),
        (9, '9'),
        (0, '0'),
        ('origin', 'origin'),
        ('', ''),
    ])
    def test_value_is_normalized(self, value, expected):
        """Booleans, None and numbers are stored as config values."""
        config = GitConfig(CONFIG_FILE)
        config.set('core', 'key', value)
        assert config.config == {'core': {'key': expected}}

    def test_creates_nested_sections(self):
        """Setting a key creates the missing section."""
        config = GitConfig(CONFIG_FILE)
        config.set('remote "origin"', 'url', 'https://example.com/repo.git')
        assert config.config == {
            'remote "origin"': {'url': 'https://example.com/repo.git'},
        }


class TestPop:
    def test_pops_existing(self, fs):
        """An existing key is removed and its value returned."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        assert config.pop('core', 'bare') == 'false'
        assert config.config == {'core': {}}

    def test_missing_key_returns_default(self):
        """A missing key returns the default without touching the config."""
        config = GitConfig(CONFIG_FILE)
        assert config.pop('core', 'missing') is None
        assert config.pop('core', 'missing', 'fallback') == 'fallback'
        assert config.config == {}

    def test_missing_section_returns_default(self):
        """A missing section returns the default without touching the config."""
        config = GitConfig(CONFIG_FILE)
        assert config.pop('remote "origin"', 'url', 'fallback') == 'fallback'
        assert config.config == {}


class TestExist:
    def test_existing_and_missing(self, fs):
        """exist() answers whether the key path is present."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        config = GitConfig(CONFIG_FILE)
        config.read()
        assert config.exist('core', 'bare') is True
        assert config.exist('core', 'missing') is False
        assert config.exist('branch "master"', 'remote') is False


class TestHttpProxy:
    def test_set_proxy(self):
        """A proxy is set for both http and https."""
        config = GitConfig(CONFIG_FILE)
        config.http_proxy('http://127.0.0.1:7890')
        assert config.config == {
            'http': {'proxy': 'http://127.0.0.1:7890'},
            'https': {'proxy': 'http://127.0.0.1:7890'},
        }

    def test_unset_proxy(self, fs):
        """An empty proxy removes both settings."""
        fs.create_file(CONFIG_FILE, contents="""\
[http]
\tproxy = http://127.0.0.1:7890
[https]
\tproxy = http://127.0.0.1:7890
""")
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.http_proxy('')
        assert config.config == {'http': {}, 'https': {}}

    def test_unset_proxy_when_absent(self):
        """Removing a proxy that is not set is a no-op."""
        config = GitConfig(CONFIG_FILE)
        config.http_proxy('')
        assert config.config == {}


class TestSslVerify:
    def test_verify_on(self):
        """ssl_verify(True) sets http.sslVerify to true."""
        config = GitConfig(CONFIG_FILE)
        config.ssl_verify(True)
        assert config.config == {'http': {'sslVerify': 'true'}}

    def test_verify_off(self):
        """ssl_verify(False) sets http.sslVerify to false."""
        config = GitConfig(CONFIG_FILE)
        config.ssl_verify(False)
        assert config.config == {'http': {'sslVerify': 'false'}}


class TestInitClient:
    def test_sets_client_defaults(self):
        """The client deploy defaults are written to core and index."""
        config = GitConfig(CONFIG_FILE)
        config.init_client()
        assert config.config == {
            'core': {'autocrlf': 'true', 'compression': '9'},
            'index': {'version': '4'},
        }


class TestPopGithubActionConfig:
    def test_removes_github_section(self, fs):
        """The GitHub action extraheader section is removed, others stay."""
        fs.create_file(CONFIG_FILE, contents="""\
[http "https://github.com/"]
\textraheader = AUTHORIZATION: basic dXNlcjpwYXNz
[http "https://example.com/"]
\textraheader = AUTHORIZATION: basic b3RoZXI=
[core]
\tbare = false
""")
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.pop_github_action_config()
        assert config.config == {
            'http "https://example.com/"': {'extraheader': 'AUTHORIZATION: basic b3RoZXI='},
            'core': {'bare': 'false'},
        }

    def test_no_github_section(self):
        """A config without the GitHub action section is untouched."""
        config = GitConfig(CONFIG_FILE)
        config.set('core', 'bare', False)
        config.pop_github_action_config()
        assert config.config == {'core': {'bare': 'false'}}


class TestRemoteSeturl:
    def test_adds_new_remote(self):
        """A new remote gets the url and the default fetch refspec."""
        config = GitConfig(CONFIG_FILE)
        config.remote_seturl('origin', 'https://example.com/repo.git')
        assert config.config == {
            'remote "origin"': {
                'url': 'https://example.com/repo.git',
                'fetch': '+refs/heads/*:refs/remotes/origin/*',
            },
        }

    def test_replaces_url_and_keeps_fetch(self, fs):
        """An existing remote keeps its fetch refspec when the url changes."""
        fs.create_file(CONFIG_FILE, contents="""\
[remote "origin"]
\turl = https://example.com/old.git
\tfetch = +refs/heads/master:refs/remotes/origin/master
""")
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.remote_seturl('origin', 'https://example.com/new.git')
        assert config.config == {
            'remote "origin"': {
                'url': 'https://example.com/new.git',
                'fetch': '+refs/heads/master:refs/remotes/origin/master',
            },
        }


class TestRemoteRm:
    def test_removes_remote(self, fs):
        """The named remote section is removed, others stay."""
        fs.create_file(CONFIG_FILE, contents="""\
[remote "origin"]
\turl = https://example.com/repo.git
[remote "mirror"]
\turl = https://example.com/mirror.git
""")
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.remote_rm('origin')
        assert config.config == {
            'remote "mirror"': {'url': 'https://example.com/mirror.git'},
        }

    def test_missing_remote_is_noop(self):
        """Removing a remote that does not exist is a no-op."""
        config = GitConfig(CONFIG_FILE)
        config.remote_rm('origin')
        assert config.config == {}


class TestBranchSet:
    def test_sets_branch_tracking(self):
        """The branch section gets the remote and merge ref."""
        config = GitConfig(CONFIG_FILE)
        config.branch_set('origin', 'master')
        assert config.config == {
            'branch "master"': {
                'remote': 'origin',
                'merge': 'refs/heads/master',
            },
        }

    def test_overwrites_existing(self):
        """Setting the branch again replaces the remote."""
        config = GitConfig(CONFIG_FILE)
        config.branch_set('origin', 'master')
        config.branch_set('mirror', 'master')
        assert config.config == {
            'branch "master"': {
                'remote': 'mirror',
                'merge': 'refs/heads/master',
            },
        }


class TestBranchPop:
    def test_removes_branch(self, fs):
        """The named branch section is removed, others stay."""
        fs.create_file(CONFIG_FILE, contents="""\
[branch "master"]
\tremote = origin
\tmerge = refs/heads/master
[branch "dev"]
\tremote = origin
\tmerge = refs/heads/dev
""")
        config = GitConfig(CONFIG_FILE)
        config.read()
        config.branch_pop('master')
        assert config.config == {
            'branch "dev"': {
                'remote': 'origin',
                'merge': 'refs/heads/dev',
            },
        }

    def test_missing_branch_is_noop(self):
        """Removing a branch that does not exist is a no-op."""
        config = GitConfig(CONFIG_FILE)
        config.branch_pop('master')
        assert config.config == {}


class TestContextManager:
    def test_read_and_write_on_exit(self, fs):
        """Entering reads the file, exiting writes the changes."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        with GitConfig(CONFIG_FILE) as config:
            assert config.config == {'core': {'bare': 'false'}}
            config.set('core', 'bare', True)
        assert atomic_read_text(CONFIG_FILE) == '[core]\nbare = true\n\n'

    def test_unchanged_config_file_untouched(self, fs):
        """Exiting without changes leaves the file as it was."""
        fs.create_file(CONFIG_FILE, contents='[core]\n\tbare = false\n')
        with GitConfig(CONFIG_FILE) as config:
            assert config.config == {'core': {'bare': 'false'}}
        assert atomic_read_text(CONFIG_FILE) == '[core]\n\tbare = false\n'
