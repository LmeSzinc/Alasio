"""
The CI entry: generate and publish the packs of one config from a checkout.

The run-directory entry (`alasio.deploy_dev.main`) lists a config folder, clones
and fetches repositories into its run directory, and keeps the packs, locks and
logs there. The CI entry runs in a CI job that already checked out the source
repository, so none of those folders may be used as the source:

    --repo PATH             existing git checkout, read only, never cloned/fetched
    --config-file PATH      config file read from the git tree at HEAD, never from
                            the local working tree
    --work-dir PATH         output root for pack/, publish/ and log/
    --trigger-commit SHA    commit sha1 that triggered the CI run, required
    --no-expect-tags        allow a checkout that holds no tags, for a repository
                            that has none: tags are expected by default because
                            a checkout without them usually did not fetch them

All three path arguments and the trigger commit are required and have no
default. The run is refused before any step, generate included, when the
trigger commit is not the checkout HEAD or not the head of the branch the
config names: the config, the generated version and the published channel
always belong to the triggering commit. The config blob must also be the
formatted output of its model, see PackRepoModel / GitOverCdnModel: a model
change that leaves the committed file different (new fields or help comments)
is refused until the file is updated with `python -m alasio.deploy_dev.example.update`.
The CI entry has its own argument parser and does not accept the arguments of `main.py`.

Usage:
    python -m alasio.deploy_dev.main_ci \\
        --repo . \\
        --config-file .github/pack.yaml \\
        --work-dir D:/AlasPackCI \\
        --trigger-commit "$GITHUB_SHA"

    python -m alasio.deploy_dev.main_ci \\
        --repo . --config-file .github/pack.yaml --work-dir D:/AlasPackCI \\
        --trigger-commit "$GITHUB_SHA" --action=generate

Example config files and a CI workflow are in `alasio/deploy_dev/example`:
`packconfig.yml` is a pack config with every field, `packgen.yml` is a
GitHub Actions workflow that runs `alasio.deploy_dev.main_ci`.
"""

import argparse
import functools
import os
import posixpath
import sys

import trio

from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.main import SERVERS
from alasio.deploy_dev.pack_server.gate import RunDirError, check_work_dir
from alasio.deploy_dev.pack_server.model import (
    STEPS, ConfigError, PackRepoConfig, RunSteps, read_config_type_source, require_formatted, require_valid
)
from alasio.deploy_dev.pack_server.publish.lock import ChannelLock
from alasio.deploy_dev.pack_server.run import config_log_name
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.calc import abspath
from alasio.git.repo import GitRepo
from alasio.git.stage.gitref import GitRef
from alasio.logger import logger
from alasio.logger.utils import stringify_event


class CIError(Exception):
    """
    Raised when the CI checkout is not usable for the commit that triggered the run.

    The CI entry generates the version and publishes the channel of the trigger
    commit: the checkout must hold the full git history, its HEAD, the commit
    the config is read from, the head of the branch the config names and the
    lookback branches the config names, all in a complete repository. A
    mismatch means the job checked out something else (a pull request merge
    commit, another branch, a stale or partial checkout) or a shallow clone
    without the history the packs are built from; no step may run, generate
    included, before the inputs are fixed.
    """


def _repo_relative_path(config_file, repo_path):
    """
    Resolve the path of a config to a repo-relative posix path.

    A relative value is taken relative to the repository root. An absolute
    value is made relative to the repository root. The local file does not
    need to exist: the path only names a blob in the git tree. A path that
    leaves the repository is refused here, before the git tree is asked.

    Args:
        config_file (str): Path of the config, repo-relative or absolute
        repo_path (str): Root of the repository

    Returns:
        str: '/'-separated path relative to the repository root

    Raises:
        ConfigError: If the path is not inside the repository
    """
    raw = str(config_file or '')
    if os.path.isabs(raw):
        try:
            raw = os.path.relpath(raw, str(repo_path))
        except ValueError:
            # Windows raises ValueError for a path on another drive
            raise ConfigError(
                f'Config file "{config_file}" is not inside the repository "{repo_path}"'
            ) from None
    relative = posixpath.normpath(raw.replace('\\', '/'))
    if relative == '..' or relative.startswith('../'):
        raise ConfigError(
            f'Config file "{config_file}" is not inside the repository "{repo_path}"')
    return relative


def _read_blob(repo, commit, path):
    """
    Read a file blob from a commit.

    Args:
        repo (GitRepo): Read-only repo
        commit (str): Commit sha1
        path (str): '/'-separated path inside the repository

    Returns:
        bytes: Blob content

    Raises:
        ConfigError: If the path is not a file of the commit, or is a symlink
    """
    entry = repo.get_file(commit, path)
    if entry is None:
        raise ConfigError(f'Config file "{path}" does not exist at commit {commit}')
    if entry.mode == b'120000':
        raise ConfigError(
            f'Config file "{path}" at commit {commit} is a symlink, not a file')
    return repo.cat(entry.sha1).decoded


def _load_config_from_repo(repo, config_file, repo_path, commit=None):
    """
    Read and classify a config from the git tree at a commit.

    Args:
        repo (GitRepo): Read-only repo
        config_file (str): Config path, repo-relative or absolute inside repo
        repo_path (str): Root of the repository
        commit (str, optional): Commit sha1 to read the config from. Defaults
            to None, the checkout HEAD

    Returns:
        PackRepoConfig | GitOverCdnConfig: Config read from the git blob

    Raises:
        ConfigError: If HEAD, the path, the Type or a required field is not
            usable
    """
    relative = _repo_relative_path(config_file, repo_path)
    if commit is None:
        commit = repo.head_get()
    if not commit:
        raise ConfigError(f'Checkout has no HEAD commit: "{repo_path}"')
    source = _read_blob(repo, commit, relative)
    type_value = read_config_type_source(source, relative)
    if type_value == GitOverCdnConfig.TYPE:
        return GitOverCdnConfig.from_source(source, relative)
    return PackRepoConfig.from_source(source, relative)


class GitRepoCI(GitRepo):
    """
    A GitRepo read from an existing CI checkout.

    The checkout is read only: nothing is cloned, fetched or written. Local
    branches may be missing while their remote-tracking branch exists, so a
    lookup of ``refs/heads/{name}`` falls back to ``refs/remotes/origin/{name}``
    without writing a ref.
    """

    def ref_get(self, ref):
        """
        Resolve a ref, preferring the remote branch for a local branch name.

        Args:
            ref (str): Ref to resolve, e.g. refs/heads/master

        Returns:
            str: Commit sha1, '' when the ref does not exist
        """
        prefix = 'refs/heads/'
        if ref.startswith(prefix):
            branch = ref[len(prefix):]
            sha1 = super().ref_get(f'refs/remotes/origin/{branch}')
            if sha1:
                return sha1
        return super().ref_get(ref)

    def head_get(self, head=None):
        """
        Get current git HEAD or ORIG_HEAD.

        HEAD is the commit this checkout is on, so it is resolved by a plain
        GitRef: the origin fallback of ref_get applies to the branch lookups
        of the config, not to the ref HEAD names.

        Args:
            head (str, optional): None to get head with fallback, or input
                specific head. Defaults to None

        Returns:
            str: sha1, or empty string ""
        """
        return GitRef(self.path).head_get(head)

    def check_complete(self):
        """
        Require the checkout to hold the full git history and objects.

        A shallow checkout (e.g. actions/checkout with the default
        fetch-depth: 1) misses the parents the lookback window walks, and a
        partial clone keeps its objects on a promisor remote and fetches them
        on demand, so the run would silently generate incomplete packs or fail
        midway. Both are refused before any step runs.

        Raises:
            CIError: If .git/shallow lists boundary commits or the checkout is
                a partial clone
        """
        shallow = self.get_shallow()
        if shallow:
            raise CIError(
                f'Checkout "{self.path}" is a shallow clone ({len(shallow)} boundary commits), '
                f'its git history is incomplete: configure the checkout with fetch-depth: 0 '
                f'(e.g. actions/checkout fetch-depth: 0 and fetch-tags: true)')
        self.check_partial()

    def check_partial(self):
        """
        Require the checkout to hold its objects locally.

        A partial clone (git clone --filter=..., or actions/checkout with
        sparse-checkout, which sets filter: blob:none) keeps its objects on a
        promisor remote and fetches them on demand. This entry reads .git
        objects directly and cannot trigger the lazy fetch, so reading a missing
        object fails midway. The checkout is refused before any step runs.

        Raises:
            CIError: If the checkout holds a promisor pack or promisor config
        """
        reasons = []
        if self.has_promisor_pack():
            reasons.append('promisor pack files')
        if self.has_promisor_config():
            reasons.append('promisor config')
        if not reasons:
            return
        raise CIError(
            f'Checkout "{self.path}" is a partial clone ({", ".join(reasons)}), '
            f'its objects are fetched on demand and unsupported: configure the '
            f'checkout without a filter and without sparse-checkout '
            f'(actions/checkout: do not set filter or sparse-checkout)')

    def check_lookback_branches(self, branches, main_branch=''):
        """
        Require the checkout to hold every configured lookback branch.

        The lookback skips a branch that the checkout does not hold with a
        warning, so the versions of that branch and their update packs would
        silently be dropped. The checkout is refused before any step runs.

        Args:
            branches (list[str]): Branch names of LookbackConfig.LookbackBranch
            main_branch (str): Branch to pack of RepoConfig.Branch, checked by
                check_branch_head already. Defaults to ''

        Raises:
            CIError: If any branch other than the empty name, main_branch and
                repeated names is not in the checkout
        """
        missing = []
        seen = set()
        for name in branches:
            if not name or name == main_branch or name in seen:
                continue
            seen.add(name)
            if not self.ref_get(f'refs/heads/{name}'):
                missing.append(name)
        if not missing:
            return
        names = ', '.join(f'"{name}"' for name in missing)
        refspecs = ', '.join(
            f'+refs/heads/{name}:refs/remotes/origin/{name}' for name in missing)
        raise CIError(
            f'Checkout "{self.path}" misses the lookback branches {names}: '
            f'configure the checkout to fetch all branches (fetch-depth: 0) or '
            f'add the refspecs {refspecs}')

    def check_tags(self, expect_tags=True):
        """
        Require the checkout to hold tags when the repository is expected to have them.

        A checkout that did not fetch tags looks exactly like a repository that
        has no tags: neither writes anything into .git. Tags are therefore
        expected by default, so a missing fetch-tags is reported instead of
        silently dropping the tagged lookback versions. A repository that truly
        has no tags disables the check with --no-expect-tags.

        Args:
            expect_tags (bool): Require at least one tag. Defaults to True

        Raises:
            CIError: If expect_tags is True and the checkout holds no tag
        """
        if not expect_tags:
            return
        if not self.tags:
            raise CIError(
                f'Checkout "{self.path}" holds no tags: if the repository has tags, '
                f'the checkout did not fetch them (configure fetch-depth: 0 or '
                f'fetch-tags: true); if the repository has no tags, pass --no-expect-tags')

    def checkout_head(self, trigger_commit):
        """
        Require the checkout HEAD to be the trigger commit.

        Args:
            trigger_commit (str): Commit sha1 that triggered the CI run

        Returns:
            str: The commit sha1 of HEAD, equal to trigger_commit

        Raises:
            CIError: If the checkout has no HEAD, or HEAD is another commit
        """
        head = self.head_get()
        if not head:
            raise CIError(f'Checkout has no HEAD commit: "{self.path}"')
        if head != trigger_commit:
            raise CIError(
                f'Checkout HEAD {head} is not the trigger commit {trigger_commit}, '
                f'repo="{self.path}"')
        return head

    def check_branch_head(self, branch, trigger_commit):
        """
        Require the trigger commit to be the head of the configured branch.

        Args:
            branch (str): Branch named by RepoConfig.Branch of the config
            trigger_commit (str): Commit sha1 that triggered the CI run

        Returns:
            str: The commit sha1 of the branch head, equal to trigger_commit

        Raises:
            CIError: If the branch does not exist, or its head is another commit
        """
        branch_commit = self.ref_get(f'refs/heads/{branch}')
        if not branch_commit:
            raise CIError(f'No such branch "{branch}" at repo {self.path}')
        if branch_commit != trigger_commit:
            raise CIError(
                f'Branch "{branch}" is at {branch_commit}, not the trigger commit '
                f'{trigger_commit}, repo="{self.path}"')
        return branch_commit

    def get_pack_config(self, config_file, commit=None):
        """
        Read the pack config from the git tree at a commit.

        Args:
            config_file (str): Config path, repo-relative or absolute inside
                the repository
            commit (str, optional): Commit sha1 to read the config from.
                Defaults to None, the checkout HEAD

        Returns:
            PackRepoConfig | GitOverCdnConfig: Config read from the git blob

        Raises:
            ConfigError: If HEAD, the path, the Type or a required field is not
                usable
        """
        return _load_config_from_repo(self, config_file, self.path, commit=commit)


def _is_commit_sha(value):
    """
    Whether a value is a full 40 character commit sha1.

    Args:
        value (str): Value to check

    Returns:
        bool: True if the value is 40 hexadecimal characters
    """
    if len(value) != 40:
        return False
    return all(char in '0123456789abcdefABCDEF' for char in value)


def _path_arg(value):
    """
    Resolve a command line path argument against the current directory.

    Args:
        value (str): Path argument

    Returns:
        PathStr: Absolute path
    """
    return PathStr.new(abspath(value))


def build_parser():
    """
    Build the argument parser of the CI entry.

    Returns:
        argparse.ArgumentParser: Parser of the command line
    """
    parser = argparse.ArgumentParser(
        prog='python -m alasio.deploy_dev.main_ci',
        description='Generate and publish the packs of one config from an existing '
                    'git checkout, using a separate work directory for outputs',
        allow_abbrev=False,
    )
    parser.add_argument(
        '--repo', required=True,
        help='path of the existing git checkout, required (no default)',
    )
    parser.add_argument(
        '--config-file', required=True,
        help='path of the config inside the repository, read from the git tree at the '
             'trigger commit',
    )
    parser.add_argument(
        '--work-dir', required=True,
        help='output root for pack/, publish/ and log/, required (no default)',
    )
    parser.add_argument(
        '--trigger-commit', required=True,
        help='commit sha1 that triggered the CI run, required (no default): '
             'it must be the checkout HEAD and the head of the branch the config names',
    )
    parser.add_argument(
        '--no-expect-tags', dest='expect_tags', action='store_false',
        help='allow a checkout that holds no tags, for a repository that has none: tags '
             'are expected by default because a checkout without them usually did not '
             'fetch them (fetch-depth: 0 / fetch-tags: true)',
    )
    parser.add_argument(
        '--action', choices=STEPS, default='',
        help="run one step alone: 'generate' writes the workspace, 'upload' publishes "
             'the generation the workspace holds. Without it both steps run',
    )
    parser.add_argument(
        '--dry-run', choices=STEPS, default='',
        help="plan one step instead of running it: 'generate' reports what the workspace "
             "would become, 'upload' what the mirror would receive from the workspace",
    )
    return parser


def parse_args(argv=None):
    """
    Parse the command line of the CI entry.

    Args:
        argv (list[str]): Arguments of the call, sys.argv[1:] by default

    Returns:
        argparse.Namespace: repo, config_file, work_dir, trigger_commit,
            expect_tags, action, dry_run and steps

    Raises:
        SystemExit: If the arguments are invalid
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    for name, flag in (
        ('repo', '--repo'),
        ('config_file', '--config-file'),
        ('work_dir', '--work-dir'),
        ('trigger_commit', '--trigger-commit'),
    ):
        if not getattr(args, name):
            parser.error(f'{flag} must not be empty')
    if not _is_commit_sha(args.trigger_commit):
        parser.error('--trigger-commit must be a 40 character commit sha1')
    args.trigger_commit = args.trigger_commit.lower()
    if args.action and args.dry_run:
        parser.error(
            f'--action {args.action} runs a step and --dry-run {args.dry_run} plans '
            f'one: one run does one of the two')
    try:
        args.steps = RunSteps(action=args.action, dry_run=args.dry_run)
    except ValueError as e:
        parser.error(str(e))
    return args


async def run_config(kind, config, repo, steps=None):
    """
    Run one config under the lock of its channel, in its own log file.

    Args:
        kind (str): 'pack' or 'git', the Type of the config
        config (PackRepoConfig | GitOverCdnConfig): Config read from the repo
        repo (GitRepoCI): Read-only checkout repo, set as the repo cache of
            the run
        steps (RunSteps): Which steps run, which only plan. Defaults to None,
            both steps run

    Returns:
        list[UploadResult] | LatestInfo | None: What the run returns

    Raises:
        ConfigError: If the config is refused
        RunDirError: If the work directory is not usable
        Exception: If the run fails at a retryable step
    """
    steps = steps or RunSteps()
    runner_cls = SERVERS[kind][1]
    runner = runner_cls(config)
    runner.repo = repo
    workspace = config.data.workspace_name
    with logger.log_file(config_log_name(workspace)):
        logger.hr(f'Running {kind} config "{config.file}"', level=0)
        try:
            async with ChannelLock(workspace).alocked():
                result = await runner.run_config(steps=steps)
        except ConfigError:
            raise
        except Exception:
            logger.exception(f'Config "{config.file}" failed')
            raise
        logger.info(f'Config "{config.file}" done')
        return result


def main(argv=None):
    """
    Command line entry of the CI pack generation.

    Args:
        argv (list[str]): Arguments of the call, sys.argv[1:] by default

    Raises:
        SystemExit: 0 when the run succeeded, 1 when it failed at a retryable
            step, 2 when the arguments, the work directory, the configuration or
            the CI checkout are not usable
    """
    args = parse_args(argv)
    # CI logs are public: traceback locals may hold credentials read from the
    # environment (COS secret key, 123pan password), so leave them out for the
    # whole run. Game scripts keep the default locals for debugging.
    logger.mute_traceback_locals()
    repo_path = _path_arg(args.repo)
    work_dir = _path_arg(args.work_dir)
    try:
        check_work_dir(work_dir, repo_path)
        work_dir.makedirs(exist_ok=True)
    except RunDirError as e:
        # no log yet: the log file would live under the work directory
        print(f'error: {e}', file=sys.stderr)
        raise SystemExit(2) from None
    # the process root is the work directory: logs and any default path never
    # point at the source checkout
    env.set_project_root(work_dir)
    logger.hr('Start', level=0)
    try:
        repo = GitRepoCI(repo_path).read_lazy()
        repo.check_complete()
        repo.check_tags(args.expect_tags)
        trigger = args.trigger_commit
        head = repo.checkout_head(trigger)
        config = repo.get_pack_config(args.config_file, commit=head)
        kind = config.TYPE
        require_valid(config)
        # a file written by an older model or edited by hand is refused so the
        # operator updates it and commits the change
        require_formatted(config)
        repo.check_branch_head(config.data.Repo.Branch, trigger)
        repo.check_lookback_branches(
            config.data.Lookback.LookbackBranch, config.data.Repo.Branch)
        # validate the workspace name before taking a lock or writing anything
        _ = config.data.workspace_name
        trio.run(functools.partial(
            run_config, kind, config, repo, args.steps))
    except ConfigError as e:
        logger.error(stringify_event(e))
        raise SystemExit(2) from None
    except CIError as e:
        logger.error(stringify_event(e))
        raise SystemExit(2) from None
    except RunDirError as e:
        logger.error(stringify_event(e))
        raise SystemExit(2) from None
    except Exception as e:  # noqa: BLE001 - runtime failure is exit code 1
        logger.error(stringify_event(e))
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
