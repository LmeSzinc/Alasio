"""
Tests for the CI entry: its own parser, the three required paths, the read-only
git repo of the checkout, and the run with outputs under the work directory.
"""
import os
from types import SimpleNamespace

import pytest

import alasio.deploy_dev.main as main_module
import alasio.deploy_dev.main_ci as ci_module
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.pack_server.model import STEP_GENERATE, STEP_UPLOAD, ConfigError, PackRepoConfig, RunSteps
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.git.stage.gitref import GitRef
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import use_memory_lock

pytestmark = [
    pytest.mark.parallel,
]

TRIGGER = 'a' * 40
OTHER = 'b' * 40

PATHS = [
    '--repo', '/repo',
    '--config-file', 'pack.yaml',
    '--work-dir', '/work',
    '--trigger-commit', TRIGGER,
]

PACK_CONFIG = b"""\
Type: pack
Repo:
  Remote: https://github.com/Author/Repo
  Author: Author
  Repo: Repo
  Branch: master
Lookback:
  LookbackBranch:
    - dev
"""

GIT_CONFIG = b"""\
Type: git
Repo:
  Remote: https://github.com/Author/Repo
  Author: Author
  Repo: Repo
  Branch: master
"""


def make_repo():
    """
    Build a mock repo with a pack config and a git config at HEAD.

    Returns:
        MockGitRepo: The repo
    """
    repo = MockGitRepo()
    repo.register_commit('c1', parents=None, tree='tree', author_time=100)
    repo.register_file('c1', '.github/pack.yaml', PACK_CONFIG)
    repo.register_file('c1', '.github/git.yaml', GIT_CONFIG)
    repo.register_branch('master', 'c1')
    repo.register_branch('dev', 'c1')
    repo.register_head('c1')
    return repo


def parse(argv):
    """Parse arguments, assert a usage error of the CI parser."""
    with pytest.raises(SystemExit) as e:
        ci_module.parse_args(argv)
    return e.value.code


class TestParseArgs:
    """The CI parser has three required path arguments and nothing of main.py."""

    def test_three_paths_are_required(self):
        """Omitting any one of --repo, --config-file, --work-dir is a usage error."""
        for missing in ('--repo', '--config-file', '--work-dir'):
            argv = []
            skip = False
            for item in PATHS:
                if item == missing:
                    skip = True
                    continue
                if skip:
                    skip = False
                    continue
                argv.append(item)
            assert parse(argv) == 2, missing

    def test_all_paths(self):
        """The three path arguments and the trigger commit are parsed, with no step selected."""
        args = ci_module.parse_args(PATHS)
        assert args.repo == '/repo'
        assert args.config_file == 'pack.yaml'
        assert args.work_dir == '/work'
        assert args.trigger_commit == TRIGGER
        assert args.expect_tags is True
        assert args.steps == RunSteps()

    def test_expect_tags_is_on_by_default(self):
        """Tags are expected unless --no-expect-tags is passed."""
        assert ci_module.parse_args(PATHS).expect_tags is True
        assert ci_module.parse_args(PATHS + ['--no-expect-tags']).expect_tags is False
        assert parse(PATHS + ['--expect-tags']) == 2
        assert parse(PATHS + ['--expect-tags=false']) == 2

    def test_trigger_commit_is_required(self):
        """Omitting --trigger-commit is a usage error."""
        assert parse(PATHS[:-2]) == 2

    @pytest.mark.parametrize('value', [
        '', 'abc', 'z' * 40, 'a' * 39, 'a' * 41, 'a' * 39 + 'g',
    ])
    def test_trigger_commit_must_be_a_full_sha1(self, value):
        """The trigger commit must be a full 40 character hexadecimal sha1."""
        argv = PATHS[:-1] + [value]
        assert parse(argv) == 2

    def test_trigger_commit_is_normalized_to_lowercase(self):
        """An upper case sha1 names the same commit."""
        args = ci_module.parse_args(PATHS[:-1] + [TRIGGER.upper()])
        assert args.trigger_commit == TRIGGER

    @pytest.mark.parametrize('flag', [
        '--root', '--config', '--host', '--port', 'serve',
    ])
    def test_main_arguments_are_refused(self, flag):
        """The arguments of main.py are not part of the CI parser."""
        argv = PATHS + ([flag] if flag == 'serve' else [flag, 'x'])
        assert parse(argv) == 2

    def test_action_and_dry_run(self):
        """The step switches have the RunSteps semantics, and are exclusive."""
        args = ci_module.parse_args(PATHS + ['--action=generate'])
        assert args.steps == RunSteps(action=STEP_GENERATE)
        args = ci_module.parse_args(PATHS + ['--dry-run=upload'])
        assert args.steps == RunSteps(dry_run=STEP_UPLOAD)
        assert parse(PATHS + ['--action=generate', '--dry-run=upload']) == 2
        assert parse(PATHS + ['--dry-run']) == 2

    def test_empty_value_is_refused(self):
        """An explicit empty path is not accepted as a missing default."""
        argv = list(PATHS)
        argv[1] = ''
        with pytest.raises(SystemExit) as e:
            ci_module.parse_args(argv)
        assert e.value.code == 2

    def test_main_rejects_ci_arguments(self):
        """main.py does not accept the arguments of the CI entry."""
        for argv in (
            ['--repo', '/repo'],
            ['--config-file', 'pack.yaml'],
            ['--work-dir', '/work'],
            ['--trigger-commit', TRIGGER],
        ):
            with pytest.raises(SystemExit) as e:
                main_module.parse_args(argv)
            assert e.value.code == 2


class TestRepoRelativePath:
    """The path of a config is resolved to a repo-relative posix path."""

    @pytest.mark.parametrize('given, expected', [
        ('pack.yaml', 'pack.yaml'),
        ('.github/pack.yaml', '.github/pack.yaml'),
        ('sub/../pack.yaml', 'pack.yaml'),
        ('.github\\pack.yaml', '.github/pack.yaml'),
    ])
    def test_relative(self, given, expected):
        """A relative path is normalized against the repo root."""
        assert ci_module._repo_relative_path(given, '/repo') == expected

    def test_absolute_inside(self):
        """An absolute path inside the repo becomes the relative same path."""
        repo = os.path.abspath('repo')
        file = os.path.join(repo, 'config', 'pack.yaml')
        assert ci_module._repo_relative_path(file, repo) == 'config/pack.yaml'

    def test_absolute_outside(self):
        """An absolute path outside the repo is refused before the tree is asked."""
        repo = os.path.abspath('repo')
        file = os.path.join(os.path.dirname(repo), 'pack.yaml')
        with pytest.raises(ConfigError) as e:
            ci_module._repo_relative_path(file, repo)
        assert str(e.value) == (
            f'Config file "{file}" is not inside the repository "{repo}"')

    def test_escape_is_refused(self):
        """A relative path escaping the repo is refused before the tree is asked."""
        repo = make_repo()
        with pytest.raises(ConfigError, match='is not inside the repository'):
            ci_module._load_config_from_repo(repo, '../pack.yaml', '/repo')


class TestLoadConfigFromRepo:
    """The config is read from the git tree at HEAD."""

    def test_pack_config(self):
        """A pack config is classified and read from the blob, without a local file."""
        repo = make_repo()
        config = ci_module._load_config_from_repo(repo, '.github/pack.yaml', '/repo')
        assert isinstance(config, PackRepoConfig)
        assert config.file == '.github/pack.yaml'
        assert config.read_only is True
        assert config.data.Repo.Author == 'Author'
        assert config.data.Lookback.LookbackBranch == ['dev']

    def test_git_config(self):
        """A git config is classified and read from the blob."""
        repo = make_repo()
        config = ci_module._load_config_from_repo(repo, '.github/git.yaml', '/repo')
        assert isinstance(config, GitOverCdnConfig)
        assert config.data.Repo.Repo == 'Repo'

    def test_missing_type_is_pack(self):
        """A config without Type is a pack config."""
        repo = make_repo()
        content = PACK_CONFIG.replace(b'Type: pack\n', b'')
        repo.register_file('c1', 'pack.yaml', content)
        config = ci_module._load_config_from_repo(repo, 'pack.yaml', '/repo')
        assert isinstance(config, PackRepoConfig)
        assert config.data.Type == 'pack'

    def test_missing_file(self):
        """A path that does not exist at HEAD is reported."""
        repo = make_repo()
        with pytest.raises(ConfigError, match='does not exist at commit c1'):
            ci_module._load_config_from_repo(repo, '.github/none.yaml', '/repo')

    def test_symlink_file_is_refused(self, monkeypatch):
        """A config path that is a symlink is refused, its blob is a link target."""
        repo = make_repo()
        real = repo.get_file

        def get_file(commit, path):
            entry = real(commit, path)
            if commit == 'c1' and path == '.github/pack.yaml':
                return SimpleNamespace(sha1=entry.sha1, mode=b'120000', path=path)
            return entry

        monkeypatch.setattr(repo, 'get_file', get_file)
        with pytest.raises(ConfigError) as e:
            ci_module._load_config_from_repo(repo, '.github/pack.yaml', '/repo')
        assert str(e.value) == (
            'Config file ".github/pack.yaml" at commit c1 is a symlink, not a file')

    def test_symlink_file_at_explicit_commit_is_refused(self, monkeypatch):
        """A symlink at the commit given is refused too."""
        repo = make_repo()
        repo.register_commit('c2', parents=['c1'], tree='tree2', author_time=200)
        repo.register_file('c2', '.github/pack.yaml', b'.github/git.yaml')
        real = repo.get_file

        def get_file(commit, path):
            entry = real(commit, path)
            if commit == 'c2' and path == '.github/pack.yaml':
                return SimpleNamespace(sha1=entry.sha1, mode=b'120000', path=path)
            return entry

        monkeypatch.setattr(repo, 'get_file', get_file)
        with pytest.raises(ConfigError) as e:
            ci_module._load_config_from_repo(
                repo, '.github/pack.yaml', '/repo', commit='c2')
        assert str(e.value) == (
            'Config file ".github/pack.yaml" at commit c2 is a symlink, not a file')

    def test_explicit_commit_overrides_head(self):
        """The config is read from the commit given, not always from HEAD."""
        repo = make_repo()
        repo.register_commit('c2', parents=['c1'], tree='tree2', author_time=200)
        repo.register_file(
            'c2', '.github/pack.yaml',
            PACK_CONFIG.replace(b'Branch: master', b'Branch: next'))
        config = ci_module._load_config_from_repo(
            repo, '.github/pack.yaml', '/repo', commit='c2')
        assert config.data.Repo.Branch == 'next'

    def test_unknown_type(self):
        """An unknown Type is refused with its file name."""
        repo = make_repo()
        repo.register_file('c1', 'bad.yaml', b'Type: wheel\n')
        with pytest.raises(ConfigError, match="Unknown Type 'wheel'"):
            ci_module._load_config_from_repo(repo, 'bad.yaml', '/repo')

    def test_no_head(self):
        """A repo without HEAD has no config to read."""
        repo = make_repo()
        repo.register_head('')
        with pytest.raises(ConfigError, match='no HEAD'):
            ci_module._load_config_from_repo(repo, '.github/pack.yaml', '/repo')

    def test_not_a_git_checkout(self, fs):
        """A folder without .git is answered by the git reader, not a stat check."""
        fs.create_dir('/not_git')
        repo = ci_module.GitRepoCI('/not_git').read_lazy()
        with pytest.raises(ConfigError, match='no HEAD'):
            repo.get_pack_config('pack.yaml')


class TestGitRepoCI:
    """GitRepoCI prefers remote-tracking branches without writing refs."""

    def test_branch_ref_falls_back_to_origin(self, monkeypatch):
        """A branch only present as refs/remotes/origin resolves for refs/heads."""
        refs = {
            'refs/remotes/origin/dev': 'remote-dev',
            'refs/heads/dev': 'local-dev',
        }
        asked = []

        def fake_ref_get(self, ref):
            asked.append(ref)
            return refs.get(ref, '')

        monkeypatch.setattr(GitRef, 'ref_get', fake_ref_get)
        repo = ci_module.GitRepoCI.__new__(ci_module.GitRepoCI)
        assert repo.ref_get('refs/heads/dev') == 'remote-dev'
        assert asked == ['refs/remotes/origin/dev']

    def test_branch_ref_falls_back_to_local(self, monkeypatch):
        """A local branch without an origin ref still resolves."""
        refs = {'refs/heads/dev': 'local-dev'}
        asked = []

        def fake_ref_get(self, ref):
            asked.append(ref)
            return refs.get(ref, '')

        monkeypatch.setattr(GitRef, 'ref_get', fake_ref_get)
        repo = ci_module.GitRepoCI.__new__(ci_module.GitRepoCI)
        assert repo.ref_get('refs/heads/dev') == 'local-dev'
        assert asked == ['refs/remotes/origin/dev', 'refs/heads/dev']

    def test_other_ref_is_not_changed(self, monkeypatch):
        """A tag or another ref goes straight to the underlying reader."""
        asked = []

        def fake_ref_get(self, ref):
            asked.append(ref)
            return 'tag-sha'

        monkeypatch.setattr(GitRef, 'ref_get', fake_ref_get)
        repo = ci_module.GitRepoCI.__new__(ci_module.GitRepoCI)
        assert repo.ref_get('refs/tags/v1') == 'tag-sha'
        assert asked == ['refs/tags/v1']

    def test_symbolic_head_ignores_origin_branch(self, fs, monkeypatch):
        """HEAD resolves the local branch it names, not the origin branch ref_get prefers."""
        local = 'a' * 40
        origin = 'b' * 40
        fs.create_file('/repo/.git/HEAD', contents='ref: refs/heads/master')
        refs = {
            'refs/heads/master': local,
            'refs/remotes/origin/master': origin,
        }
        asked = []

        def fake_ref_get(self, ref):
            asked.append(ref)
            return refs.get(ref, '')

        monkeypatch.setattr(GitRef, 'ref_get', fake_ref_get)
        repo = ci_module.GitRepoCI('/repo')
        assert repo.head_get() == local
        assert repo.ref_get('refs/heads/master') == origin
        assert asked == ['refs/heads/master', 'refs/remotes/origin/master']

    def test_symbolic_head_without_local_branch_is_empty(self, fs):
        """HEAD does not fall back to refs/remotes/origin when its local ref is missing."""
        fs.create_file('/repo/.git/HEAD', contents='ref: refs/heads/master')
        fs.create_dir('/repo/.git/refs/remotes/origin')
        fs.create_file(
            '/repo/.git/refs/remotes/origin/master', contents='b' * 40)
        repo = ci_module.GitRepoCI('/repo')
        assert repo.head_get() == ''
        assert repo.ref_get('refs/heads/master') == 'b' * 40

    def test_detached_head(self, fs):
        """A detached HEAD returns the sha1 stored in the HEAD file."""
        sha = 'c' * 40
        fs.create_file('/repo/.git/HEAD', contents=sha)
        repo = ci_module.GitRepoCI('/repo')
        assert repo.head_get() == sha


class FakeConfig:
    """A minimal config object for the entry tests."""

    TYPE = 'pack'
    file = 'pack.yaml'
    errors = []
    source = b''

    class data:
        workspace_name = 'Author_Repo_master'

        class Repo:
            Branch = 'master'

        class Lookback:
            LookbackBranch = []

    def formatted_text(self):
        return ''


class FakeRepoCI:
    """A fake checkout repo recording the config path and commit it read."""

    def __init__(self, path):
        self.path = path
        self.read = []
        self.head = TRIGGER
        self.refs = {'refs/heads/master': TRIGGER}
        self.shallow = []
        self.promisor_pack = False
        self.promisor_config = False
        self.tags = ['v1.0']

    def read_lazy(self):
        return self

    def check_complete(self):
        if self.shallow:
            raise ci_module.CIError(
                f'Checkout "{self.path}" is a shallow clone ({len(self.shallow)} boundary commits), '
                f'its git history is incomplete: configure the checkout with fetch-depth: 0 '
                f'(e.g. actions/checkout fetch-depth: 0 and fetch-tags: true)')
        self.check_partial()

    def check_partial(self):
        reasons = []
        if self.promisor_pack:
            reasons.append('promisor pack files')
        if self.promisor_config:
            reasons.append('promisor config')
        if not reasons:
            return
        raise ci_module.CIError(
            f'Checkout "{self.path}" is a partial clone ({", ".join(reasons)}), '
            f'its objects are fetched on demand and unsupported: configure the '
            f'checkout without a filter and without sparse-checkout '
            f'(actions/checkout: do not set filter or sparse-checkout)')

    def check_tags(self, expect_tags=True):
        if expect_tags and not self.tags:
            raise ci_module.CIError(
                f'Checkout "{self.path}" holds no tags: if the repository has tags, '
                f'the checkout did not fetch them (configure fetch-depth: 0 or '
                f'fetch-tags: true); if the repository has no tags, pass --no-expect-tags')

    def checkout_head(self, trigger_commit):
        if not self.head:
            raise ci_module.CIError(f'Checkout has no HEAD commit: "{self.path}"')
        if self.head != trigger_commit:
            raise ci_module.CIError(
                f'Checkout HEAD {self.head} is not the trigger commit {trigger_commit}, '
                f'repo="{self.path}"')
        return self.head

    def check_branch_head(self, branch, trigger_commit):
        branch_commit = self.refs.get(f'refs/heads/{branch}', '')
        if not branch_commit:
            raise ci_module.CIError(f'No such branch "{branch}" at repo {self.path}')
        if branch_commit != trigger_commit:
            raise ci_module.CIError(
                f'Branch "{branch}" is at {branch_commit}, not the trigger commit '
                f'{trigger_commit}, repo="{self.path}"')
        return branch_commit

    def check_lookback_branches(self, branches, main_branch=''):
        missing = []
        seen = set()
        for name in branches:
            if not name or name == main_branch or name in seen:
                continue
            seen.add(name)
            if not self.refs.get(f'refs/heads/{name}', ''):
                missing.append(name)
        if not missing:
            return
        names = ', '.join(f'"{name}"' for name in missing)
        refspecs = ', '.join(
            f'+refs/heads/{name}:refs/remotes/origin/{name}' for name in missing)
        raise ci_module.CIError(
            f'Checkout "{self.path}" misses the lookback branches {names}: '
            f'configure the checkout to fetch all branches (fetch-depth: 0) or '
            f'add the refspecs {refspecs}')

    def get_pack_config(self, config_file, commit=None):
        self.read.append((config_file, commit))
        return FakeConfig()


class FakeRunner:
    """A fake run class recording its config, repo cache and run."""

    calls = []

    def __init__(self, config, client=None):
        self.config = config
        self._repo = None
        FakeRunner.calls.append(('init', config))

    @property
    def repo(self):
        return self._repo

    @repo.setter
    def repo(self, value):
        self._repo = value
        FakeRunner.calls.append(('repo', value))

    async def run_config(self, steps=None):
        FakeRunner.calls.append(('run', self.config, steps, self.repo))
        return []


@pytest.fixture
def ci_env(fs, monkeypatch):
    """A fake filesystem with a repo, a work directory and the in-memory lock."""
    fs.create_dir('/repo')
    fs.create_dir('/work')
    monkeypatch.setattr(env, 'PROJECT_ROOT', PathStr.new(''))
    use_memory_lock(monkeypatch)
    FakeRunner.calls = []
    original_traceback_locals = logger.show_traceback_locals
    repo = FakeRepoCI('/repo')
    monkeypatch.setattr(ci_module, 'GitRepoCI', lambda path: repo)
    monkeypatch.setattr(ci_module, 'SERVERS', {'pack': (object, FakeRunner)})
    yield repo
    logger.mute_traceback_locals(not original_traceback_locals)


class TestCheckTags:
    """Tags are expected in the checkout unless the repository has none."""

    @staticmethod
    def make_repo(fs):
        """Build a GitRepoCI over a checkout path the in-memory filesystem lists."""
        root = fs.root_dir.path.rstrip('/\\')
        return ci_module.GitRepoCI(f'{root}/ci'), f'{root}/ci'

    def test_tag_in_loose_ref_passes(self, fs):
        """A checkout holding a loose tag passes the default check."""
        repo, path = self.make_repo(fs)
        fs.create_file(f'{path}/.git/refs/tags/v1.0', contents=TRIGGER)
        assert repo.tags == ['v1.0']
        repo.check_tags()
        repo.check_tags(True)

    def test_tag_in_packed_refs_passes(self, fs):
        """A packed tag is a tag of the checkout too."""
        repo, path = self.make_repo(fs)
        fs.create_file(
            f'{path}/.git/packed-refs',
            contents=f'{TRIGGER} refs/tags/v1.0\n')
        assert repo.tags == ['v1.0']
        repo.check_tags()

    def test_no_tags_is_refused_by_default(self, fs):
        """A checkout without tags raises CIError naming both ways to fix it."""
        repo, path = self.make_repo(fs)
        fs.create_dir(f'{path}/.git')
        assert repo.tags == []
        with pytest.raises(ci_module.CIError, match='holds no tags') as e:
            repo.check_tags()
        assert 'fetch-tags: true' in str(e.value)
        assert '--no-expect-tags' in str(e.value)

    def test_no_tags_allowed_when_disabled(self, fs):
        """A repository that has no tags passes with --no-expect-tags."""
        repo, path = self.make_repo(fs)
        fs.create_dir(f'{path}/.git')
        repo.check_tags(False)


class TestCheckComplete:
    """A shallow checkout is refused before any step runs."""

    def test_full_history_passes(self, fs):
        """A checkout without .git/shallow holds the full history."""
        fs.create_dir('/ci/.git')
        repo = ci_module.GitRepoCI('/ci')
        assert repo.get_shallow() == []
        repo.check_complete()

    def test_empty_shallow_file_passes(self, fs):
        """An empty .git/shallow is not a shallow boundary."""
        fs.create_file('/ci/.git/shallow', contents='')
        repo = ci_module.GitRepoCI('/ci')
        repo.check_complete()

    def test_shallow_checkout_is_refused(self, fs):
        """A shallow checkout raises CIError naming the fetch-depth fix."""
        fs.create_file('/ci/.git/shallow', contents=f'{TRIGGER}\n')
        repo = ci_module.GitRepoCI('/ci')
        with pytest.raises(ci_module.CIError, match='fetch-depth: 0'):
            repo.check_complete()


class TestCheckPartial:
    """A partial clone is refused before any step runs."""

    def test_full_checkout_passes(self, fs):
        """A checkout without promisor packs or config passes."""
        fs.create_dir('/ci/.git')
        repo = ci_module.GitRepoCI('/ci')
        assert repo.has_promisor_pack() is False
        assert repo.has_promisor_config() is False
        repo.check_partial()
        repo.check_complete()

    def test_promisor_pack_is_refused(self, fs):
        """A promisor pack raises CIError naming the filter and sparse-checkout fixes."""
        fs.create_file('/ci/.git/objects/pack/pack-1234.promisor')
        repo = ci_module.GitRepoCI('/ci')
        with pytest.raises(ci_module.CIError, match='partial clone') as e:
            repo.check_partial()
        assert 'promisor pack files' in str(e.value)
        assert 'filter' in str(e.value)
        assert 'sparse-checkout' in str(e.value)

    def test_promisor_config_is_refused(self, fs):
        """A promisor remote in .git/config raises CIError."""
        fs.create_file(
            '/ci/.git/config',
            contents='[remote "origin"]\n\tpromisor = true\n')
        repo = ci_module.GitRepoCI('/ci')
        with pytest.raises(ci_module.CIError, match='partial clone') as e:
            repo.check_partial()
        assert 'promisor config' in str(e.value)

    def test_complete_check_includes_partial(self, fs):
        """check_complete refuses a partial clone too."""
        fs.create_file('/ci/.git/objects/pack/pack-1234.promisor')
        repo = ci_module.GitRepoCI('/ci')
        with pytest.raises(ci_module.CIError, match='partial clone'):
            repo.check_complete()


class TestCheckLookbackBranches:
    """Every lookback branch of the config must exist in the checkout."""

    def test_no_lookback_branches_passes(self, fs):
        """A config without lookback branches passes without a ref."""
        fs.create_dir('/ci/.git')
        repo = ci_module.GitRepoCI('/ci')
        repo.check_lookback_branches([])

    def test_local_branches_pass(self, fs):
        """Local branches satisfy the check."""
        fs.create_file('/ci/.git/refs/heads/dev', contents=TRIGGER)
        fs.create_file('/ci/.git/refs/heads/bug_fix', contents=TRIGGER)
        repo = ci_module.GitRepoCI('/ci')
        repo.check_lookback_branches(['dev', 'bug_fix'])

    def test_origin_branch_fallback_passes(self, fs):
        """A branch only present as refs/remotes/origin passes through the fallback."""
        fs.create_file('/ci/.git/refs/remotes/origin/dev', contents=TRIGGER)
        repo = ci_module.GitRepoCI('/ci')
        repo.check_lookback_branches(['dev'])

    def test_packed_branch_passes(self, fs):
        """A branch only in packed-refs is a branch of the checkout too."""
        fs.create_file('/ci/.git/packed-refs', contents=f'{TRIGGER} refs/heads/dev\n')
        repo = ci_module.GitRepoCI('/ci')
        repo.check_lookback_branches(['dev'])

    def test_missing_branches_are_refused(self, fs):
        """The missing branches are listed with both ways to fetch them."""
        fs.create_file('/ci/.git/refs/heads/dev', contents=TRIGGER)
        repo = ci_module.GitRepoCI('/ci')
        with pytest.raises(ci_module.CIError, match='lookback branches') as e:
            repo.check_lookback_branches(['dev', 'bug_fix', 'feature'])
        assert str(e.value) == (
            'Checkout "/ci" misses the lookback branches "bug_fix", "feature": '
            'configure the checkout to fetch all branches (fetch-depth: 0) or '
            'add the refspecs '
            '+refs/heads/bug_fix:refs/remotes/origin/bug_fix, '
            '+refs/heads/feature:refs/remotes/origin/feature')

    def test_empty_and_main_branch_are_skipped(self, fs):
        """An empty name and the branch to pack are not checked again."""
        fs.create_dir('/ci/.git')
        repo = ci_module.GitRepoCI('/ci')
        repo.check_lookback_branches(['', 'master'], 'master')

    def test_duplicate_names_are_checked_once(self, fs):
        """A repeated missing branch is listed once."""
        fs.create_dir('/ci/.git')
        repo = ci_module.GitRepoCI('/ci')
        with pytest.raises(ci_module.CIError) as e:
            repo.check_lookback_branches(['bug_fix', 'bug_fix'])
        assert str(e.value) == (
            'Checkout "/ci" misses the lookback branches "bug_fix": '
            'configure the checkout to fetch all branches (fetch-depth: 0) or '
            'add the refspecs +refs/heads/bug_fix:refs/remotes/origin/bug_fix')


class TestTriggerCommitCheck:
    """The trigger commit checks raise CIError on any disagreement."""

    @staticmethod
    def make_repo(fs, head=TRIGGER, branch='master', branch_sha=TRIGGER):
        """Build a GitRepoCI over a checkout with the given HEAD and local branch."""
        if head is not None:
            fs.create_file('/ci/.git/HEAD', contents=head)
        if branch_sha is not None:
            fs.create_file(f'/ci/.git/refs/heads/{branch}', contents=branch_sha)
        return ci_module.GitRepoCI('/ci')

    def test_ci_error_is_not_config_error(self):
        """A checkout mismatch is its own error type, not a config error."""
        assert not issubclass(ci_module.CIError, ConfigError)

    def test_checkout_head_matches(self, fs):
        """The checkout HEAD equal to the trigger commit passes."""
        repo = self.make_repo(fs)
        assert repo.checkout_head(TRIGGER) == TRIGGER

    def test_checkout_head_mismatch(self, fs):
        """HEAD at another commit raises CIError."""
        repo = self.make_repo(fs, head=OTHER)
        with pytest.raises(ci_module.CIError, match='is not the trigger commit'):
            repo.checkout_head(TRIGGER)

    def test_checkout_without_head(self, fs):
        """A checkout without HEAD raises CIError."""
        repo = self.make_repo(fs, head=None)
        with pytest.raises(ci_module.CIError, match='no HEAD'):
            repo.checkout_head(TRIGGER)

    def test_branch_head_matches(self, fs):
        """The configured branch head equal to the trigger commit passes."""
        repo = self.make_repo(fs)
        assert repo.check_branch_head('master', TRIGGER) == TRIGGER

    def test_branch_head_mismatch(self, fs):
        """A configured branch at another commit raises CIError."""
        repo = self.make_repo(fs, branch_sha=OTHER)
        with pytest.raises(ci_module.CIError, match='not the trigger commit'):
            repo.check_branch_head('master', TRIGGER)

    def test_missing_branch(self, fs):
        """A configured branch absent from the checkout raises CIError."""
        repo = self.make_repo(fs, branch_sha=None)
        with pytest.raises(ci_module.CIError, match='No such branch "master"'):
            repo.check_branch_head('master', TRIGGER)


class TestMain:
    """The CI entry sets the work root and runs the config from the git tree."""

    def test_run_sets_project_root_to_work_dir(self, ci_env):
        """Outputs and logs go under --work-dir, which becomes env.PROJECT_ROOT."""
        with logger.mock_capture_writer():
            ci_module.main(PATHS)
        assert ci_module.env.PROJECT_ROOT == PathStr.new('/work')
        assert ci_env.read == [('pack.yaml', TRIGGER)]
        assert FakeRunner.calls[0][0] == 'init'
        assert isinstance(FakeRunner.calls[0][1], FakeConfig)
        assert FakeRunner.calls[1] == ('repo', ci_env)
        assert FakeRunner.calls[2][0] == 'run'
        assert FakeRunner.calls[2][3] is ci_env
        assert isinstance(FakeRunner.calls[2][2], RunSteps)

    def test_step_reaches_the_run(self, ci_env):
        """The optional step switches are handed to run_config."""
        with logger.mock_capture_writer():
            ci_module.main(PATHS + ['--action=upload'])
        assert FakeRunner.calls[2][2] == RunSteps(action=STEP_UPLOAD)

    def test_work_dir_created(self, ci_env, fs):
        """A work directory that does not exist yet is created."""
        argv = list(PATHS)
        argv[argv.index('--work-dir') + 1] = '/work/new'
        with logger.mock_capture_writer():
            ci_module.main(argv)
        assert fs.exists('/work/new')
        assert ci_module.env.PROJECT_ROOT == PathStr.new('/work/new')

    def test_work_dir_overlaps_repo(self, ci_env, capsys):
        """A work directory inside the source repo is refused before logging."""
        argv = list(PATHS)
        argv[argv.index('--work-dir') + 1] = '/repo/work'
        with pytest.raises(SystemExit) as e:
            ci_module.main(argv)
        assert e.value.code == 2
        assert 'overlaps the source repository' in capsys.readouterr().err
        assert FakeRunner.calls == []

    def test_config_error_exits_two(self, ci_env, monkeypatch):
        """A config error stops the run with exit code 2."""

        def fail(config_file, commit=None):
            raise ConfigError('bad config')

        monkeypatch.setattr(ci_env, 'get_pack_config', fail)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('bad config')
        assert FakeRunner.calls == []

    def test_a_formatted_config_passes(self, ci_env, monkeypatch):
        """A config blob that is the formatted output of the model runs."""
        config = PackRepoConfig.from_source(PACK_CONFIG, 'pack.yaml')
        source = config.formatted_text().encode('utf-8')
        ci_env.refs['refs/heads/dev'] = TRIGGER
        monkeypatch.setattr(
            ci_env, 'get_pack_config',
            lambda config_file, commit=None: PackRepoConfig.from_source(source, 'pack.yaml'))
        with logger.mock_capture_writer():
            ci_module.main(PATHS)
        assert FakeRunner.calls[2][0] == 'run'

    def test_a_config_not_in_the_model_format_exits_two(self, ci_env, monkeypatch):
        """A config blob that differs from the formatted output of the model is refused."""
        monkeypatch.setattr(
            ci_env, 'get_pack_config',
            lambda config_file, commit=None: PackRepoConfig.from_source(PACK_CONFIG, 'pack.yaml'))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('is not the formatted output of the current model')
        assert capture.fd.any_contains('python -m alasio.deploy_dev.example.update pack.yaml')
        assert FakeRunner.calls == []

    def test_an_unknown_config_key_exits_two(self, ci_env, monkeypatch):
        """A typo of a config key is a ConfigError before any step, exit code 2."""
        source = PACK_CONFIG + b'Publishh:\n  cos-main:\n    Driver: cos\n'
        monkeypatch.setattr(
            ci_env, 'get_pack_config',
            lambda config_file, commit=None: PackRepoConfig.from_source(source, 'pack.yaml'))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('Publishh')
        assert FakeRunner.calls == []

    def test_runtime_error_exits_one(self, ci_env, monkeypatch):
        """A failure inside the run is a retryable failure, exit code 1."""

        async def fail(self, steps=None):
            raise RuntimeError('network down')

        monkeypatch.setattr(FakeRunner, 'run_config', fail)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 1
        assert capture.fd.any_contains('network down')

    def test_runtime_error_hides_traceback_locals(self, ci_env, monkeypatch):
        """CI logs are public: a runtime failure does not print traceback locals."""
        secret = 'DUMMY_COS_SECRET_KEY_ABCDEFGHIJKLMNOP'

        async def fail(self, steps=None):
            secret_key = secret
            raise RuntimeError('network down')

        monkeypatch.setattr(FakeRunner, 'run_config', fail)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 1
        assert capture.fd.any_contains('network down')
        assert capture.fd.any_contains('RuntimeError: network down')
        assert not capture.fd.any_contains(secret)
        assert not capture.backend.any_contains(secret)


class TestTriggerCommitGuard:
    """The trigger commit, the checkout HEAD and the config branch head must agree."""

    def test_head_at_another_commit_is_refused(self, ci_env):
        """The config is not read when the checkout HEAD is another commit."""
        ci_env.head = OTHER
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('is not the trigger commit')
        assert ci_env.read == []
        assert FakeRunner.calls == []

    def test_branch_at_another_commit_is_refused(self, ci_env):
        """The run does not start when the branch head is another commit."""
        ci_env.refs['refs/heads/master'] = OTHER
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('not the trigger commit')
        assert ci_env.read == [('pack.yaml', TRIGGER)]
        assert FakeRunner.calls == []

    def test_missing_head_is_refused(self, ci_env):
        """A checkout without HEAD is refused before reading the config."""
        ci_env.head = ''
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('no HEAD')
        assert ci_env.read == []
        assert FakeRunner.calls == []

    def test_missing_branch_is_refused(self, ci_env):
        """A branch the config names that is not in the checkout is refused."""
        ci_env.refs = {}
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS)
        assert e.value.code == 2
        assert capture.fd.any_contains('No such branch "master"')
        assert FakeRunner.calls == []

    @pytest.mark.parametrize('extra', [
        [], ['--action=generate'], ['--dry-run=generate'], ['--action=upload'],
    ])
    def test_no_tags_is_refused(self, ci_env, extra):
        """The default tag check runs before every step, generate included."""
        ci_env.tags = []
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS + extra)
        assert e.value.code == 2
        assert capture.fd.any_contains('holds no tags')
        assert capture.fd.any_contains('--no-expect-tags')
        assert ci_env.read == []
        assert FakeRunner.calls == []

    def test_no_tags_allowed_when_disabled(self, ci_env):
        """--no-expect-tags lets a repository without tags run."""
        ci_env.tags = []
        with logger.mock_capture_writer():
            ci_module.main(PATHS + ['--no-expect-tags'])
        assert ci_env.read == [('pack.yaml', TRIGGER)]
        assert FakeRunner.calls[2][0] == 'run'

    @pytest.mark.parametrize('extra', [
        [], ['--action=generate'], ['--dry-run=generate'], ['--action=upload'],
    ])
    def test_shallow_checkout_is_refused(self, ci_env, extra):
        """The shallow check runs before every step, generate included."""
        ci_env.shallow = [TRIGGER]
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS + extra)
        assert e.value.code == 2
        assert capture.fd.any_contains('fetch-depth: 0')
        assert ci_env.read == []
        assert FakeRunner.calls == []

    @pytest.mark.parametrize('extra', [
        [], ['--action=generate'], ['--dry-run=generate'], ['--action=upload'],
    ])
    @pytest.mark.parametrize('kind', ['promisor_pack', 'promisor_config'])
    def test_partial_clone_is_refused(self, ci_env, extra, kind):
        """The partial clone check runs before every step, generate included."""
        setattr(ci_env, kind, True)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS + extra)
        assert e.value.code == 2
        assert capture.fd.any_contains('partial clone')
        assert capture.fd.any_contains('sparse-checkout')
        assert ci_env.read == []
        assert FakeRunner.calls == []

    @pytest.mark.parametrize('extra', [
        [], ['--action=generate'], ['--dry-run=generate'], ['--action=upload'],
    ])
    def test_missing_lookback_branch_is_refused(self, ci_env, extra, monkeypatch):
        """The lookback branch check runs before every step, generate included."""
        monkeypatch.setattr(
            FakeConfig.data.Lookback, 'LookbackBranch', ['dev', 'bug_fix'])
        ci_env.refs['refs/heads/dev'] = TRIGGER
        with logger.mock_capture_writer() as capture:
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS + extra)
        assert e.value.code == 2
        assert capture.fd.any_contains('lookback branches "bug_fix"')
        assert capture.fd.any_contains('+refs/heads/bug_fix:refs/remotes/origin/bug_fix')
        assert ci_env.read == [('pack.yaml', TRIGGER)]
        assert FakeRunner.calls == []

    def test_lookback_branches_present_pass(self, ci_env, monkeypatch):
        """The run proceeds when every lookback branch is in the checkout."""
        monkeypatch.setattr(
            FakeConfig.data.Lookback, 'LookbackBranch', ['dev', 'bug_fix'])
        ci_env.refs['refs/heads/dev'] = TRIGGER
        ci_env.refs['refs/heads/bug_fix'] = TRIGGER
        with logger.mock_capture_writer():
            ci_module.main(PATHS)
        assert ci_env.read == [('pack.yaml', TRIGGER)]
        assert FakeRunner.calls[2][0] == 'run'

    @pytest.mark.parametrize('extra', [
        [], ['--action=generate'], ['--dry-run=generate'], ['--action=upload'],
    ])
    def test_generate_and_upload_are_both_refused(self, ci_env, extra):
        """The gate runs before every step, generate included."""
        ci_env.refs['refs/heads/master'] = OTHER
        with logger.mock_capture_writer():
            with pytest.raises(SystemExit) as e:
                ci_module.main(PATHS + extra)
        assert e.value.code == 2
        assert FakeRunner.calls == []
