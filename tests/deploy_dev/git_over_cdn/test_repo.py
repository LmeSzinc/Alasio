"""
Tests of `Repo`, the flow of one config from the window to the barrier.

The flow is the place where the order of the steps is the guarantee: the zips,
then the info, then the manifest, then the barrier, then the cleanup. A fake
tool cannot prove that a zip is readable, so these tests build a real
repository and pack it with the git of the machine: what is pinned here is the
generation a client can download, the file that is written last, the run that
changes nothing, the new commit that builds one pair, and a failed commit that
leaves the previous version serving.

The repository and the run directory are on the real disk and not in the
in-memory filesystem: the clone is on the disk, and the fake filesystem would
hide it from the reader of the refs.
"""
import hashlib
import os
import secrets
import tempfile

import pytest

from alasio.base.pretty import pretty_size
from alasio.deploy_dev.git_over_cdn import repo as module
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.pack_git import GitPackTool
from alasio.deploy_dev.git_over_cdn.repo import Repo
from alasio.deploy_dev.git_over_cdn.repo_latest import RepoLatest
from alasio.deploy_dev.pack_server.manifest import LOCAL_MANIFEST_FILE, Manifest
from alasio.deploy_dev.pack_server.model import LookbackConfig, RepoConfig
from alasio.deploy_dev.pack_server.progress import SIZE_COLUMN
from alasio.deploy_dev.pack_server.repo_export import REPO_DIR
from alasio.ext import env
from alasio.ext.concurrent.cmd import CmdlineError, run_cmd
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import file_remove
from alasio.git.repo import GitRepo
from alasio.logger import logger
from alasio.testing import git_server
from tests.deploy_dev.git_over_cdn.conftest import verify_generation

pytestmark = [
    pytest.mark.parallel,
]

REMOTE = 'https://github.com/LmeSzinc/AzurLaneAutoScript'
CHANNEL = 'LmeSzinc_AzurLaneAutoScript_master'

# seconds a read-only query of a test repository may run
GIT_TIMEOUT = 120

# the window is the latest commit and the one before it: a run of this flow
# builds one update pack, which keeps the assertions on one pair
MAX_COMMIT_COUNT = 2


def require_git():
    """
    Skip a test that needs the git executable, but never on CI.

    Raises:
        pytest.fail: On CI, when git does not answer
        pytest.skip: Locally, when git does not answer
    """
    try:
        run_cmd(['git', '--version'], timeout=GIT_TIMEOUT)
    except CmdlineError:
        if env.CI:
            pytest.fail('this test needs the git executable, and CI must run it')
        pytest.skip('git is not installed')


def make_config():
    """
    Build the config of the repo, a window of the latest commit and one before.

    Returns:
        GitOverCdnModel: The config
    """
    return GitOverCdnModel(
        Repo=RepoConfig(Remote=REMOTE, Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'),
        Lookback=LookbackConfig(
            MaxCommitCount=MAX_COMMIT_COUNT, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0),
    )


class CountingTool:
    """
    A tool that runs the real one and counts the pairs it was asked to pack.

    A run that keeps every zip must not call git at all, and the only way to
    see that from the flow is to count the calls of the tool it was given.
    """

    def __init__(self, tool):
        """
        Args:
            tool (GitPackTool): The tool the calls are forwarded to
        """
        self.tool = tool
        self.calls = []

    def pack(self, want, have, thin=False):
        """
        Args:
            want (str): Commit the client updates to
            have (str): Commit the client already has
            thin (bool): Passed through to the real tool

        Returns:
            bytes: The pack of the pair
        """
        self.calls.append((want, have))
        return self.tool.pack(want, have, thin)

    def idx(self, pack_data):
        """
        Args:
            pack_data (bytes): The pack to index

        Returns:
            bytes: Its idx
        """
        return self.tool.idx(pack_data)


def make_gen(repo, tool=None):
    """
    Build a flow over a clone of the repository.

    Args:
        repo (GitRepository): Repository of the test
        tool (object, optional): Tool of the build. Defaults to None, one built
            from the clone

    Returns:
        Repo: The flow of the config
    """
    return Repo(GitRepo(repo.path).read_lazy(), make_config(), tool=tool)


def update_log(gen, latest, old, files=2, kept=False):
    """The complete log of the update pack and release export steps."""
    workspace = gen.base.workspace
    if kept:
        size = pretty_size(os.stat(gen.base.zip_file(old)).st_size).rjust(SIZE_COLUMN)
        packs = (
            f'INFO |   SAME    1/1    {size} {latest}/{old}.zip\n'
            f'INFO | Update packs of "{CHANNEL}" generated: 1 versions, 1 kept, 0 built, latest={latest}\n')
    else:
        packs = (
            f'INFO |   BUILD    1/1              {latest}/{old}.zip\n'
            f'INFO | Writing update pack: {old} -> {latest}, "{workspace}/{latest}/{old}.zip"\n'
            f'INFO | Update packs of "{CHANNEL}" generated: 1 versions, 0 kept, 1 built, latest={latest}\n')
    return f"""\
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
INFO | Generating update packs of "{CHANNEL}": 1 versions, latest={latest}
{packs}------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Exporting the release tree of "{CHANNEL}": version={latest}
INFO | Exported the working tree of {latest} to "{workspace}/.repo": {files} files
INFO | The version has no config/deploy.template.yaml, no deploy config is exported
INFO | Touched {files} release files of "{workspace}/.repo"
"""


def commit_log(gen, latest, files=3, private=2, write_version=True, manifest='write',
               latest_write=True, delete_lines=(), kept=7, removed=0, stop=''):
    """The complete log of the commit step."""
    workspace = gen.base.workspace
    text = f"""\
------------------------------------------- VERSION INFO -------------------------------------------
INFO | VERSION INFO
"""
    if stop == 'version':
        return text
    if write_version:
        text += f'INFO | Writing version info of "{CHANNEL}": 1 update packs, "{workspace}/{latest}/info.json"\n'
    text += """\
--------------------------------------------- MANIFEST ---------------------------------------------
INFO | MANIFEST
"""
    if stop == 'manifest':
        return text
    text += f'INFO | Manifest of "{CHANNEL}": version={latest}, {files} files, {private} private\n'
    if manifest == 'write':
        text += f"""\
INFO | Write local manifest: "{workspace}/.manifest.json"
INFO | Write manifest: "{workspace}/manifest.json"
"""
    else:
        text += f"""\
INFO | Local manifest exists, skipped: "{workspace}/.manifest.json"
INFO | Manifest exists, skipped: "{workspace}/manifest.json"
"""
    text += """\
------------------------------------------- LATEST INFO --------------------------------------------
INFO | LATEST INFO
"""
    if latest_write:
        text += f'INFO | Writing latest info: commit={latest}, "{workspace}/latest.json"\n'
    text += """\
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
"""
    for line in delete_lines:
        text += line + '\n'
    text += f"""\
INFO | Cleaned up "{CHANNEL}": {kept} files kept, {removed} removed
INFO | Repo "{CHANNEL}" committed
"""
    return text


def logged(expected, action):
    """Run an action capturing its complete log and assert it."""
    with logger.mock_capture_writer() as capture:
        error = None
        try:
            result = action()
        except BaseException as e:  # noqa: BLE001 - asserted after the log
            error = e
    assert capture.concat() == expected
    if error is not None:
        raise error
    return result


def generate(gen, latest, old, files=2, update_kept=False, **commit_kwargs):
    """Run the generation and commit steps of a flow, asserting their complete log."""
    result = []

    def action():
        gen.run()
        result.append(gen.commit())

    logged(
        update_log(gen, latest, old, files=files, kept=update_kept) + commit_log(gen, latest, **commit_kwargs),
        action)
    return result[0]


@pytest.fixture
def repository(monkeypatch):
    """
    A repository of three commits on master, and a run directory of the flow.

    Yields:
        tuple[GitRepository, str, str, str]: The repository and its commits,
            oldest first
    """
    require_git()
    folder = PathStr.new(env.ALASIO_TEMP).joinpath(f'git_over_cdn_flow_{secrets.token_hex(8)}')
    folder.makedirs(exist_ok=True)
    # the run directory is outside the library: the gate refuses a folder of the
    # library itself, and the temp folder of the project is one of them
    run = PathStr.new(tempfile.gettempdir()).joinpath(
        f'git_over_cdn_run_{secrets.token_hex(8)}')
    try:
        path = folder.joinpath('server')
        git_server.git('init', '--quiet', path)
        # the machine of a developer or of a runner may have no identity
        # configured, and a commit cannot be written without one
        git_server.git('-C', path, 'config', 'user.name', 'alasio')
        git_server.git('-C', path, 'config', 'user.email', 'alasio@example.com')
        repo = git_server.GitRepository(path)
        first = repo.commit({'a.txt': b'first\n'})
        second = repo.commit({'a.txt': b'second\n'}, parent=first)
        third = repo.commit({'a.txt': b'third\n', 'b.txt': b'new\n'}, parent=second)
        repo.update_ref('refs/heads/master', third)
        # the run directory of the server, a folder that exists: check_run_dir
        # refuses a missing one
        run.makedirs(exist_ok=True)
        monkeypatch.setattr(env, 'PROJECT_ROOT', run)
        yield repo, first, second, third
    finally:
        git_server.remove_folder(folder)
        git_server.remove_folder(run)


class TestGeneration:
    def test_the_record_is_a_step_of_the_flow(self, repository):
        """The barrier exists before the first step, like every other step."""
        repo, first, second, third = repository
        gen = make_gen(repo)

        assert isinstance(gen.latest, RepoLatest)
        assert gen.latest is gen.latest

    def test_the_shape_of_a_generation(self, repository):
        """The workspace holds the barrier, the contract, the info, one zip and the release tree."""
        repo, first, second, third = repository
        gen = make_gen(repo)

        info = generate(gen, third, second)

        base = gen.base
        assert base.workspace == env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)
        assert base.window == [third, second]
        assert base.zip_file(second).exists()
        assert base.info_file(third).exists()
        assert base.manifest_file.exists()
        assert base.workspace.joinpath('latest.json').exists()
        assert info.commit == third

    def test_the_release_tree_is_the_version(self, repository):
        """The working tree of the release is a checkout of the version in the clone."""
        repo, first, second, third = repository
        gen = make_gen(repo)
        generate(gen, third, second)

        root = gen.base.workspace.joinpath(REPO_DIR)
        assert root.joinpath('a.txt').atomic_read_bytes() == b'third\n'
        assert root.joinpath('b.txt').atomic_read_bytes() == b'new\n'
        # the release folder is a working tree of the version, not a clone
        assert not root.joinpath('.git').exists()

    def test_the_release_tree_is_private(self, repository):
        """The tree is recorded, and a mirror never publishes it."""
        repo, first, second, third = repository
        gen = make_gen(repo)
        generate(gen, third, second)

        files, private = gen.base.repo_manifest()
        assert files == sorted(['latest.json', f'{third}/info.json', f'{third}/{second}.zip'])
        assert f'{REPO_DIR}/a.txt' in private

    def test_the_contract_of_the_generation(self, repository):
        """The manifest names the files a client may download, and their barrier."""
        repo, first, second, third = repository
        gen = make_gen(repo)
        generate(gen, third, second)

        manifest = Manifest.from_file(gen.base.manifest_file)
        barrier = gen.base.workspace.joinpath('latest.json').atomic_read_bytes()
        assert manifest.channel == CHANNEL
        assert manifest.version == third
        assert manifest.checksum == hashlib.sha1(barrier).hexdigest()
        assert manifest.files == sorted([
            'latest.json',
            f'{third}/info.json',
            f'{third}/{second}.zip',
        ])
        # the output of the flow is what its contract names, proven here
        assert verify_generation(manifest, gen.base.workspace) == 3

    def test_the_barrier_is_the_last_file(self, repository, monkeypatch):
        """The manifest is written before the barrier it attests, and the barrier last."""
        repo, first, second, third = repository
        gen = make_gen(repo)
        written = []
        from alasio.deploy_dev.git_over_cdn import repo_latest as latest_module
        from alasio.deploy_dev.pack_server import manifest as manifest_module

        def record(module):
            real = module.atomic_write

            def write(file, data):
                written.append(str(file))
                real(file, data)

            monkeypatch.setattr(module, 'atomic_write', write)

        record(latest_module)
        record(manifest_module)

        generate(gen, third, second)

        base = gen.base
        assert written == [
            str(base.info_file(third)),
            str(base.workspace.joinpath(LOCAL_MANIFEST_FILE)),
            str(base.manifest_file),
            str(base.workspace.joinpath('latest.json')),
        ]

    def test_run_returns_none(self, repository):
        """A step of the flow leaves its result on the disk, not in the caller."""
        repo, first, second, third = repository

        gen = make_gen(repo)
        assert logged(update_log(gen, third, second), gen.run) is None

    def test_commit_before_run(self, repository):
        """A version whose artifacts were not generated is never published."""
        repo, first, second, third = repository

        with pytest.raises(RuntimeError, match='Repo.run'):
            make_gen(repo).commit()

    def test_a_stray_file_is_removed(self, repository):
        """The cleanup removes every file the run did not touch."""
        repo, first, second, third = repository
        gen = make_gen(repo)
        logged(update_log(gen, third, second), gen.run)
        stray = gen.base.workspace.joinpath('stray.txt')
        stray.atomic_write(b'not of this run')

        logged(commit_log(
            gen, third, delete_lines=('INFO |   DEL     1/1              stray.txt',),
            kept=7, removed=1), gen.commit)

        assert not stray.exists()


class TestRerun:
    def test_the_second_run_builds_nothing(self, repository):
        """Every kept zip proves itself, so the next run calls no git and writes no info."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        info = first_gen.base.info_file(third).atomic_read_bytes()

        tool = CountingTool(GitPackTool(repo.path))
        second_gen = make_gen(repo, tool=tool)
        generate(second_gen, third, second, update_kept=True, write_version=False,
                 manifest='skip', latest_write=False)

        assert tool.calls == []
        assert second_gen.base.info_file(third).atomic_read_bytes() == info
        assert second_gen.base.zip_file(second).exists()

    def test_the_same_generation_keeps_the_barrier_bytes(self, repository):
        """A no-change run does not re-encode the barrier it found."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        barrier = first_gen.base.workspace.joinpath('latest.json').atomic_read_bytes()

        second_gen = make_gen(repo)
        generate(second_gen, third, second, update_kept=True, write_version=False,
                 manifest='skip', latest_write=False)

        assert second_gen.base.workspace.joinpath('latest.json').atomic_read_bytes() == barrier

    def test_a_new_commit_builds_one_pair(self, repository):
        """The new latest gets its zip, and the folder of the previous one is removed."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        fourth = repo.commit({'a.txt': b'fourth\n'}, parent=third)
        repo.update_ref('refs/heads/master', fourth)

        tool = CountingTool(GitPackTool(repo.path))
        second_gen = make_gen(repo, tool=tool)
        generate(second_gen, fourth, third, files=1, private=1, delete_lines=(
            'INFO |   DEL     1/4              .repo/b.txt',
            f'INFO |   DEL     2/4              {third}/{second}.zip',
            f'INFO |   DEL     3/4              {third}/info.json',
            f'INFO |   DEL     4/4              {third}  folder',
        ), kept=6, removed=4)

        base = second_gen.base
        assert tool.calls == [(fourth, third)]
        assert base.zip_file(third).exists()
        assert not base.version_folder(third).exists()


class TestPlan:
    def test_the_plan_of_a_cold_workspace(self, repository):
        """A workspace with nothing on it plans one build and four records, and writes nothing."""
        repo, first, second, third = repository
        gen = make_gen(repo)

        with logger.mock_capture_writer() as capture:
            kept, missing = gen.plan()

        assert (kept, missing) == ([], [second])
        root = gen.base.workspace.joinpath('.repo')
        assert capture.concat() == f"""\
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
INFO | Plan of update packs for "{CHANNEL}": 1 versions, latest={third}
INFO |   BUILD    1/1              {third}/{second}.zip
INFO | Plan of update packs for "{CHANNEL}": 0 kept, 1 to build
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Would export the working tree of {third} to "{root}": 2 files
INFO | The version has no config/deploy.template.yaml, no deploy config is exported
--------------------------------------------- RECORDS ----------------------------------------------
INFO | RECORDS
INFO |   WOULD WRITE    1/4              {third}/info.json
INFO |   WOULD WRITE    2/4              .manifest.json  local
INFO |   WOULD WRITE    3/4              manifest.json
INFO |   WOULD WRITE    4/4              latest.json  barrier
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO | Plan of stale files for "{CHANNEL}": nothing to remove
"""
        assert not gen.base.workspace.exists()

    def test_the_plan_of_a_warm_workspace(self, repository):
        """Every record of an unchanged generation is SAME, sized by the file on the disk."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        workspace = first_gen.base.workspace
        sizes = {
            name: pretty_size(os.stat(workspace.joinpath(name)).st_size).rjust(SIZE_COLUMN)
            for name in (f'{third}/info.json', '.manifest.json', 'manifest.json', 'latest.json')
        }
        zip_size = pretty_size(os.stat(first_gen.base.zip_file(second)).st_size).rjust(SIZE_COLUMN)

        with logger.mock_capture_writer() as capture:
            kept, missing = make_gen(repo).plan()

        assert (kept, missing) == ([second], [])
        root = workspace.joinpath('.repo')
        assert capture.concat() == f"""\
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
INFO | Plan of update packs for "{CHANNEL}": 1 versions, latest={third}
INFO |   SAME    1/1    {zip_size} {third}/{second}.zip
INFO | Plan of update packs for "{CHANNEL}": 1 kept, 0 to build
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Would export the working tree of {third} to "{root}": 2 files
INFO | The version has no config/deploy.template.yaml, no deploy config is exported
--------------------------------------------- RECORDS ----------------------------------------------
INFO | RECORDS
INFO |   SAME    1/4    {sizes[f'{third}/info.json']} {third}/info.json
INFO |   SAME    2/4    {sizes['.manifest.json']} .manifest.json  local
INFO |   SAME    3/4    {sizes['manifest.json']} manifest.json
INFO |   SAME    4/4    {sizes['latest.json']} latest.json  barrier
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO | Plan of stale files for "{CHANNEL}": nothing to remove
"""

    def test_the_plan_of_a_new_commit(self, repository):
        """The pair of the new version is built, and the old generation is listed for removal."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        fourth = repo.commit({'a.txt': b'fourth\n'}, parent=third)
        repo.update_ref('refs/heads/master', fourth)
        workspace = first_gen.base.workspace

        with logger.mock_capture_writer() as capture:
            kept, missing = make_gen(repo).plan()

        assert (kept, missing) == ([], [third])
        root = workspace.joinpath('.repo')
        assert capture.concat() == f"""\
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
INFO | Plan of update packs for "{CHANNEL}": 1 versions, latest={fourth}
INFO |   BUILD    1/1              {fourth}/{third}.zip
INFO | Plan of update packs for "{CHANNEL}": 0 kept, 1 to build
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Would export the working tree of {fourth} to "{root}": 1 files
INFO | The version has no config/deploy.template.yaml, no deploy config is exported
--------------------------------------------- RECORDS ----------------------------------------------
INFO | RECORDS
INFO |   WOULD WRITE    1/4              {fourth}/info.json
INFO |   WOULD WRITE    2/4              .manifest.json  local
INFO |   WOULD WRITE    3/4              manifest.json
INFO |   WOULD WRITE    4/4              latest.json  barrier
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO |   WOULD DEL    1/4              .repo/b.txt
INFO |   WOULD DEL    2/4              {third}/{second}.zip
INFO |   WOULD DEL    3/4              {third}/info.json
INFO |   WOULD DEL    4/4              {third}  folder
INFO | Plan of stale files for "{CHANNEL}": 4 to remove
"""

    def test_the_cleanup_of_a_run_removes_the_planned_entries(self, repository):
        """The plan of the stale files is the set the next commit removes."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        fourth = repo.commit({'a.txt': b'fourth\n'}, parent=third)
        repo.update_ref('refs/heads/master', fourth)
        second_gen = make_gen(repo)
        planned = [path for path, _ in second_gen.base.cleanup.plan()]
        generate(second_gen, fourth, third, files=1, private=1, delete_lines=(
            'INFO |   DEL     1/4              .repo/b.txt',
            f'INFO |   DEL     2/4              {third}/{second}.zip',
            f'INFO |   DEL     3/4              {third}/info.json',
            f'INFO |   DEL     4/4              {third}  folder',
        ), kept=6, removed=4)

        assert planned
        assert [path for path, _ in second_gen.base.cleanup.plan()] == []


class TestFailedCommit:
    def test_a_manifest_that_cannot_be_written_keeps_the_previous_barrier(self, repository, monkeypatch):
        """A commit that stops before the barrier never publishes the version."""
        repo, first, second, third = repository
        first_gen = make_gen(repo)
        generate(first_gen, third, second)
        barrier = first_gen.base.workspace.joinpath('latest.json').atomic_read_bytes()
        fourth = repo.commit({'a.txt': b'fourth\n'}, parent=third)
        repo.update_ref('refs/heads/master', fourth)
        second_gen = make_gen(repo)
        logged(update_log(second_gen, fourth, third, files=1), second_gen.run)

        def fail(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(module, 'ManifestWriter', _raise_on_run(fail))

        with pytest.raises(OSError, match='disk full'):
            logged(commit_log(second_gen, fourth, stop='manifest'), second_gen.commit)

        assert second_gen.base.workspace.joinpath('latest.json').atomic_read_bytes() == barrier

    def test_no_barrier_without_the_artifacts(self, repository):
        """A first generation that lost a zip writes no barrier and no contract."""
        repo, first, second, third = repository
        gen = make_gen(repo)
        logged(update_log(gen, third, second), gen.run)
        file_remove(gen.base.zip_file(second))

        with pytest.raises(FileNotFoundError, match='not on the disk'):
            logged(commit_log(gen, third, stop='version'), gen.commit)

        assert not gen.base.workspace.joinpath('latest.json').exists()
        assert not gen.base.manifest_file.exists()


def _raise_on_run(error):
    """
    Build a stand-in of ManifestWriter whose run() raises.

    Args:
        error (function): Called to build the error of the run

    Returns:
        type: The stand-in class
    """

    class FailingManifest:
        def __init__(self, base, latest):
            pass

        def run(self):
            raise error()

    return FailingManifest
