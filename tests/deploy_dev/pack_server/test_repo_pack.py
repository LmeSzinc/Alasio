"""
Tests for the packs of the repo tree: repo_pack.RepoPack and repo_latest.RepoLatest.

The two steps of the flow of PackRepoModel generate the packs of a version and
publish it: RepoPack writes the full pack of the latest commit and an update
pack from every lookback commit to it, RepoLatest writes latest.pack and
removes every folder except the latest one. The tests run the two steps the way
repo.Repo wires them, see PackFlow.

Every output is verified with the decode side of the library
(alasio/deploy/pack): the packs are decoded and their checksums validated, the
update packs are applied to an unpacked old version with UpdateJob and the
result is compared to the tree of the generated full pack, so the test covers
the path from the git repo to the client.

The mock repos are built inside the tests, when the fake filesystem is active:
MockGitRepo and the pack encoders read the builtin .gitattributes of the
library (env.ALASIO_ROOT), which the run_dir fixture of the conftest provides in
the fake filesystem.
"""
import os

import pytest

from alasio.deploy.pack.decode_base import PackDecodeBase
from alasio.deploy.pack.job_unpack import UnpackJob
from alasio.deploy.pack.job_update import UpdateJob
from alasio.deploy.pack.packdep import PACKDEP_PATH
from alasio.deploy.pack.server_file import LatestInfo
from alasio.deploy_dev.pack.encode_packdep import encode_packdep
from alasio.deploy_dev.pack.pack_full import PackFull
from alasio.deploy_dev.pack_server import cleanup, repo_pack
from alasio.deploy_dev.pack_server.gate import RunDirError, check_run_dir
from alasio.deploy_dev.pack_server.model import ConfigError, LookbackConfig, PackRepoModel, RepoConfig
from alasio.deploy_dev.pack_server.repo import Repo
from alasio.deploy_dev.pack_server.repo_base import RepoBase
from alasio.deploy_dev.pack_server.repo_latest import RepoLatest
from alasio.deploy_dev.pack_server.repo_pack import RepoPack
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_write, file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import join_path

pytestmark = [
    pytest.mark.parallel,
]

# rules of the mock repos: text files are lf, notes and guides are crlf
GITATTRIBUTES = (
    b'*.py text eol=lf\n'
    b'*.txt text eol=crlf\n'
    b'*.png binary\n'
)

# versions of the mock repo, a chain of commits, the oldest commit first.
# Every version carries the record types a pack can hold: A (added), M
# (modified), D (deleted), R (renamed), and the eol cases lf / crlf /
# binary, so the full pack and the update packs of the version cover them
VERSIONS = {
    'c1': {
        '.gitattributes': GITATTRIBUTES,
        'backend/__init__.py': b'',
        'backend/main.py': b'print("hello")\n',
        'docs/notes.txt': b'line 1\r\nline 2\r\n',
        'assets/logo.png': bytes(range(256)) * 4,
    },
    'c2': {
        '.gitattributes': GITATTRIBUTES,
        'backend/__init__.py': b'',
        'backend/main.py': b'print("hello")\nprint("world")\n',
        'backend/tools/helper.py': b'def helper():\n    return 1\n',
        'docs/notes.txt': b'line 1\r\nline 2\r\nline 3\r\n',
        'docs/draft.md': b'# Draft\n',
        'assets/logo.png': bytes(range(256)) * 4,
    },
    'c3': {
        '.gitattributes': GITATTRIBUTES,
        'backend/__init__.py': b'',
        'backend/main.py': b'print("hello")\nprint("world")\nprint("bye")\n',
        'backend/tools/helper.py': b'def helper():\n    return 2\n',
        'docs/guide.txt': b'line 1\r\nline 2\r\nline 3\r\n',
        'assets/logo.png': bytes(range(256)) * 8,
    },
}

# the config of the tests, the lookback day limit is off so the synthetic
# commit times of the mock repos are all inside the window
CONFIG = PackRepoModel(
    Repo=RepoConfig(
        Remote='https://github.com/Author/Repo',
        Author='Author',
        Repo='Repo',
        Branch='master',
    ),
    Lookback=LookbackConfig(MaxCommitDay=0),
)

# folder of the packs of CONFIG in the run directory, the packrepo folder
# of the workspace
PACK_ROOT = 'pack/Author_Repo_master/packrepo'

# generated dependency snapshots of the tests
PACKDEP_ENTRIES = {'demo': ('1.0', bytes(range(20)))}
PACKDEP_ENTRIES_SECOND = {'demo': ('2.0', bytes(range(20, 40)))}
PACKDEP_DATA = encode_packdep(PACKDEP_ENTRIES)
PACKDEP_DATA_SECOND = encode_packdep(PACKDEP_ENTRIES_SECOND)


class FakeDepGen:
    """
    The interface RepoPack reads from the dependency step: the published snapshots.

    The mock repos of this module are plain git trees without a dependency
    file, so the step publishes the snapshot of the version being packed only:
    no version of the window published one before it, and a snapshot of an old
    version is not a thing this step can answer (None, see
    RepoDep.snapshot_pins).
    """

    def __init__(self, published):
        self.published = published

    def snapshot_pins(self, commit):
        """No old version of the mock repo published a dependency snapshot."""
        return None

    def published_of(self, commit):
        """No old version of the mock repo published a dependency snapshot."""
        return None


class PackFlow:
    """
    The repo tree packs and the publication of their version, for the tests.

    The flow of repo.Repo runs RepoPack and then RepoLatest; the tests of this
    module run the two steps the same way, with the dependency snapshots they
    give it, the way a repo without dependencies of the flow does.
    """

    def __init__(self, repo, config=CONFIG, dep=None):
        """
        Args:
            repo (MockGitRepo): Git repo to pack
            config (PackRepoModel): Config of the repo. Defaults to CONFIG
            dep (object, optional): The dependency step, an object carrying the
                published snapshots. Defaults to None, no snapshot is packed
        """
        self.base = RepoBase(repo, config)
        self.pack = RepoPack(self.base, dep if dep is not None else FakeDepGen({}))
        self.latest = RepoLatest(self.base, self.pack)

    def run(self):
        """Generate the packs of the version."""
        self.pack.run()

    def commit(self):
        """Publish the version and clean the workspace up."""
        self.latest.run()
        self.base.cleanup.run()

    @property
    def repo_folder(self):
        """Folder of the workspace."""
        return self.base.workspace

    @property
    def pack_folder(self):
        """Folder of the packs of the repo tree."""
        return self.base.packrepo_folder

    @property
    def version_folder(self):
        """Folder of the packs of the latest version."""
        return self.pack.version_folder


def make_repo(versions, branch='master'):
    """
    Build a mock repo of a linear commit chain.

    Args:
        versions (dict): {commit: {path: content | (content, mode)}}, the
            oldest commit first, the parent of a commit is the one before it
        branch (str): Branch of the head. Defaults to 'master'.

    Returns:
        MockGitRepo: Repo, the head of the branch is the newest commit
    """
    repo = MockGitRepo()
    parent = None
    for index, (commit, files) in enumerate(versions.items()):
        for path, value in files.items():
            if isinstance(value, tuple):
                content, mode = value
            else:
                content, mode = value, 644
            repo.register_file(commit, path, content, mode=mode)
        repo.register_commit(
            commit, parents=[parent] if parent else None,
            author_name='Author', author_time=index, message=f'commit {commit}')
        parent = commit
    repo.register_branch(branch, parent)
    repo.register_head(parent)
    return repo


def push_commit(repo, commit, files, parents, branch='master', author_time=0):
    """
    Add a commit to a mock repo and move its branch to it.

    Args:
        repo (MockGitRepo): Repo to extend
        commit (str): Commit sha1 of the new commit
        files (dict): {path: content | (content, mode)} of the commit
        parents (list[str]): Parent commit sha1s
        branch (str): Branch to move. Defaults to 'master'.
        author_time (int): Author / committer time. Defaults to 0.
    """
    for path, value in files.items():
        if isinstance(value, tuple):
            content, mode = value
        else:
            content, mode = value, 644
        repo.register_file(commit, path, content, mode=mode)
    repo.register_commit(commit, parents=parents, author_name='Author', author_time=author_time,
                         message=f'commit {commit}')
    repo.register_branch(branch, commit)
    repo.register_head(commit)


def read_tree(root):
    """
    Read the working tree under a root as {path: content}.

    The log folder of the logger is not part of the tree.

    Args:
        root (str): Root folder

    Returns:
        dict[str, bytes]: {filepath: content}
    """
    tree = {}
    for folder, folders, filenames in os.walk(root):
        folders[:] = [name for name in folders if name != 'log']
        for name in filenames:
            path = os.path.join(folder, name)
            key = os.path.relpath(path, root).replace(os.sep, '/')
            tree[key] = file_read_bytes(path)
    return tree


def make_client(monkeypatch, fs, name='client'):
    """
    Move env.PROJECT_ROOT to a client folder of the fake filesystem.

    The working tree of the client is unpacked to a folder of its own: the
    packs generated by the tests live in the run directory, which is not
    part of the client tree.

    Args:
        monkeypatch (MonkeyPatch): Patcher of the test
        fs (FakeFilesystem): Fake filesystem of the test
        name (str): Name of the folder. Defaults to 'client'.

    Returns:
        PathStr: Path of the client folder
    """
    client = PathStr.new(fs.root_dir.path).joinpath(name)
    fs.create_dir(client)
    monkeypatch.setattr(env, 'PROJECT_ROOT', client)
    return client


def expected_tree(full):
    """
    The working tree of a full pack, as the client unpacks it.

    Args:
        full (PackDecodeBase): Decoder of the full pack

    Returns:
        dict[str, bytes]: {filepath: content}, the index pack included
    """
    tree = {
        path: bytes(full.catfile(info))
        for path, info in full.fileinfo.items()
        if info.edit != 2
    }
    tree['.pack/index.pack'] = bytes(full.extract_index_pack())
    return tree


def generate(repo, config=CONFIG, dep=None):
    """
    Run and commit the repo tree step, the normal flow of a publication.

    Returns:
        PackFlow: The flow that ran
    """
    gen = PackFlow(repo, config, dep=dep)
    gen.run()
    gen.commit()
    return gen


def pack_run_log(folder, latest, old_versions, full='write', updates=None):
    """
    Complete log of RepoPack.run().

    Args:
        folder (str): Folder of the packs
        latest (str): Latest commit
        old_versions (tuple[str]): Lookback commits, newest first
        full (str | tuple): 'write', 'skip', or warning lines before the write
        updates (dict | None): {old: 'write' | 'skip' | warning lines}

    Returns:
        str: Complete log
    """
    total = len(old_versions)
    lines = [f'INFO | Generating packs of "Author_Repo_master": {total + 1} versions, latest={latest}']
    full_path = f'{folder}/{latest}/full.pack'
    if full == 'skip':
        lines.append(f'INFO | Full pack exists, skipped: "{full_path}"')
    else:
        if isinstance(full, (tuple, list)):
            lines.extend(line.format(path=full_path) for line in full)
        lines.append(f'INFO | Writing full pack: "{full_path}"')
    updates = updates or {}
    for index, old in enumerate(old_versions, 1):
        action = updates.get(old, 'write')
        update_path = f'{folder}/{latest}/update_{old}.pack'
        if action == 'skip':
            lines.append(f'INFO | [{index}/{total}] Update pack exists, skipped: "{update_path}"')
            continue
        if isinstance(action, (tuple, list)):
            lines.extend(line.format(path=update_path) for line in action)
        lines.append(f'INFO | [{index}/{total}] Packing update pack from {old}')
        lines.append(f'INFO | Writing update pack: {old} -> {latest}, "{update_path}"')
    lines.append(f'INFO | Packs of "Author_Repo_master" generated, latest={latest}')
    return '\n'.join(lines) + '\n'


def commit_log(folder, latest, kept):
    """Complete log of RepoLatest.run() and RepoCleanup.run() without removals."""
    return (
        f'INFO | Writing latest info: version={latest}, "{folder}/latest.pack"\n'
        f'INFO | Cleaned up "Author_Repo_master": {kept} files kept, 0 removed\n'
    )


def unpack_log(client):
    """Complete log of unpacking a full pack into an empty client."""
    return (
        f'INFO | Unpacking data to "{client}"\n'
        f"WARNING | Failed to read the old index pack: [Errno 2] No such file or directory: '{client}/.pack/index.pack'\n"
        f'INFO | Replacing files to "{client}"\n'
        f'INFO | Unpack done\n'
    )


def update_log(client):
    """Complete log of applying an update pack."""
    return (
        f'INFO | Updating files to "{client}"\n'
        f'INFO | Replacing files to "{client}"\n'
        f'INFO | Update done\n'
    )


class TestConfigAndFolders:
    """The run directory paths of the step.

    The empty Author / Repo / Branch of a config are checked by the config
    reader, see TestPackRepoConfig in test_model.py, the step does not check
    them again.
    """

    def test_branch_with_path_separator(self, fs, run_dir):
        """A Branch that would nest the pack folder inside another config is refused."""
        config = PackRepoModel(Repo=RepoConfig(Author='Author', Repo='Repo', Branch='feature/x'))
        with pytest.raises(ConfigError):
            PackFlow(make_repo(VERSIONS), config)

    def test_pack_folder(self, fs, run_dir):
        """The folder of the packs and of the latest version are named by the config."""
        gen = PackFlow(make_repo(VERSIONS))
        assert gen.repo_folder == join_path(run_dir, 'pack', 'Author_Repo_master')
        assert gen.pack_folder == join_path(run_dir, 'pack', 'Author_Repo_master', 'packrepo')
        assert gen.version_folder == join_path(
            run_dir, 'pack', 'Author_Repo_master', 'packrepo', 'c3')

    def test_run_dir_is_a_mod(self, fs, run_dir, monkeypatch):
        """The flow refuses to run in a mod, like the config reader."""
        from alasio.deploy_dev.pack_server import repo as repo_flow

        fs.create_file(
            join_path(run_dir, 'module', 'config', '_index', 'mod_entry.yaml'), contents='name: m\n')
        # check_run_dir runs once per process (init_once), the bare check runs
        # the gate for the run directory of this test
        monkeypatch.setattr(repo_flow, 'check_run_dir', check_run_dir.__wrapped__)
        gen = Repo(make_repo(VERSIONS), CONFIG)
        with pytest.raises(RunDirError):
            gen.run()


class TestPackdep:
    """The generated .pack/packdep.pack of a repo version."""

    def test_full_pack_carries_packdep(self, fs, run_dir):
        """The full pack records the snapshot of the dependency step."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))

        full = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')))
        full.validate()
        info = full.fileinfo[PACKDEP_PATH]
        assert info.edit != 2
        assert bytes(full.catfile(info)) == PACKDEP_DATA
        # the index pack of the full pack records the file too
        index = PackDecodeBase(bytes(full.extract_index_pack()))
        assert PACKDEP_PATH in index.fileinfo

    def test_update_pack_carries_packdep(self, fs, run_dir):
        """The new side of an update pack carries the generated file."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))

        update = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack')))
        update.validate()
        info = update.fileinfo[PACKDEP_PATH]
        assert info.edit == 0
        assert bytes(update.catfile(info)) == PACKDEP_DATA

    def test_packdep_is_rebuilt_when_changed(self, fs, run_dir):
        """A kept pack with another packdep snapshot is written again."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))
        warning = (
            'WARNING | Existing pack carries another generated file, writing it again: '
            '"{path}", path=\'.pack/packdep.pack\''
        )
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES_SECOND)).run()
        expected = pack_run_log(
            folder, 'c3', ('c2', 'c1'),
            full=(warning,), updates={'c2': (warning,), 'c1': (warning,)})
        assert capture.concat() == expected

        full = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')))
        assert bytes(full.catfile(full.fileinfo[PACKDEP_PATH])) == PACKDEP_DATA_SECOND
        update = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack')))
        assert bytes(update.catfile(update.fileinfo[PACKDEP_PATH])) == PACKDEP_DATA_SECOND

    def test_packdep_is_removed_when_not_given(self, fs, run_dir):
        """A run without a dependency step removes the file from the kept packs."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))
        warning = (
            'WARNING | Existing pack carries the obsolete generated file, writing it again: '
            '"{path}", path=\'.pack/packdep.pack\''
        )
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        expected = pack_run_log(
            folder, 'c3', ('c2', 'c1'),
            full=(warning,), updates={'c2': (warning,), 'c1': (warning,)})
        assert capture.concat() == expected

        full = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')))
        assert PACKDEP_PATH not in full.fileinfo
        update = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack')))
        assert PACKDEP_PATH not in update.fileinfo

    @pytest.mark.trio
    async def test_full_pack_unpacks_packdep(self, fs, run_dir, monkeypatch):
        """A client that does not read packdep still unpacks it as a normal file."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))
        data = file_read_bytes(join_path(run_dir, PACK_ROOT, 'c3', 'full.pack'))
        client = make_client(monkeypatch, fs)
        with logger.mock_capture_writer() as capture:
            assert await UnpackJob(data).run()
        assert capture.concat() == unpack_log(client)
        assert file_read_bytes(client.joinpath(PACKDEP_PATH)) == PACKDEP_DATA

    def test_packdep_kept_when_unchanged(self, fs, run_dir, monkeypatch):
        """A complete output with the same snapshot is kept as it is."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))
        tree = read_tree(join_path(run_dir, PACK_ROOT))

        class NoPackUpdate:
            def __init__(self, *args, **kwargs):
                raise AssertionError('the pack of the version must not be built again')

        written = []
        monkeypatch.setattr(repo_pack, 'PackUpdate', NoPackUpdate)
        monkeypatch.setattr(
            repo_pack, 'atomic_write_stream', lambda file, data: written.append(str(file)))
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, dep=FakeDepGen(PACKDEP_ENTRIES)).run()
        expected = pack_run_log(
            folder, 'c3', ('c2', 'c1'), full='skip', updates={'c2': 'skip', 'c1': 'skip'})
        assert capture.concat() == expected

        assert written == []
        assert read_tree(join_path(run_dir, PACK_ROOT)) == tree


class TestRun:
    """Generation of the packs of a repo."""

    def test_full_pack(self, fs, run_dir):
        """The full pack of the latest commit is written and decodes to the version."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))

        file = join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')
        assert file.isfile()
        decoder = PackDecodeBase(file_read_bytes(file))
        decoder.validate()
        assert decoder.current_version == 'c3'
        assert decoder.old_version == ''

        # every file of the version is recorded and decodes back to the
        # git blob of the repo, the eol rule of the version applied
        for path, entry in repo.list_files('c3').items():
            info = decoder.fileinfo[path]
            assert info.edit != 2
            assert bytes(decoder.catfile(info)) == PackDecodeBase.apply_eol(
                repo.cat(entry.sha1).decoded, info.eol)
        # the commit history is packed as an extra file
        assert '.pack/history.pack' in decoder.fileinfo
        # backend/tools has no __init__.py in the version, the deleted
        # marker of the folder is added
        assert decoder.fileinfo['backend/tools/__init__.py'].edit == 2

    def test_update_packs(self, fs, run_dir):
        """An update pack from every lookback commit to the latest one is written."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()

        for old in ('c1', 'c2'):
            file = join_path(run_dir, PACK_ROOT, 'c3', f'update_{old}.pack')
            assert file.isfile()
            decoder = PackDecodeBase(file_read_bytes(file))
            decoder.validate()
            assert decoder.current_version == 'c3'
            assert decoder.old_version == old
        # every pack of the version lives in the folder of the latest commit,
        # the lookback versions have no folder of their own
        assert list(join_path(run_dir, PACK_ROOT).iter_foldernames()) == ['c3']
        # every update pack is logged with its position in the lookback window,
        # the lookback commits are the newest first
        assert capture.concat() == f"""\
INFO | Generating packs of "Author_Repo_master": 3 versions, latest=c3
INFO | Writing full pack: "{run_dir}/pack/Author_Repo_master/packrepo/c3/full.pack"
INFO | [1/2] Packing update pack from c2
INFO | Writing update pack: c2 -> c3, "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c2.pack"
INFO | [2/2] Packing update pack from c1
INFO | Writing update pack: c1 -> c3, "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c1.pack"
INFO | Packs of "Author_Repo_master" generated, latest=c3
"""

    def test_update_pack_records(self, fs, run_dir):
        """The update pack records the changes from the old version to the latest one."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))

        decoder = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'update_c2.pack')))
        # docs/notes.txt was renamed to docs/guide.txt, the content is identical
        renamed = decoder.fileinfo['docs/guide.txt']
        assert renamed.edit == 3
        assert renamed.source_path == 'docs/notes.txt'
        # docs/draft.md was deleted
        assert decoder.fileinfo['docs/draft.md'].edit == 2
        # modified files carry data, the old content is the patch dictionary
        modified = decoder.fileinfo['backend/main.py']
        assert modified.edit == 1
        assert modified.data_size > 0
        # the index pack is a normal record of the update
        assert '.pack/index.pack' in decoder.fileinfo
        assert '.pack/index.pack' in decoder.refinfo

    def test_latest_pack(self, fs, run_dir):
        """latest.pack is written by the publication, from the full pack of the run."""
        repo = make_repo(VERSIONS)
        gen = PackFlow(repo)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))
        latest = join_path(run_dir, PACK_ROOT, 'latest.pack')
        assert not latest.exists()

        with logger.mock_capture_writer() as capture:
            gen.commit()
        assert capture.concat() == commit_log(folder, 'c3', 4)
        data = file_read_bytes(latest)
        info = LatestInfo.parse(data)
        assert info.version == 'c3'
        full = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')))
        assert info.checksum == full.index_checksum
        # the checksum of the index pack, the bytes the clients hold in
        # .pack/index.pack after unpacking the full pack
        assert data == b'c3' + bytes(full.extract_index_pack())[-20:]
        # the step hands the info out, repo_manifest names the version with it
        assert gen.latest.info == info

    def test_latest_record_values(self, fs, run_dir):
        """The record names the version, its checksum and the bytes it writes."""
        gen = PackFlow(make_repo(VERSIONS))
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))

        latest = gen.latest
        assert latest.version == 'c3'
        assert latest.data == b'c3' + bytes.fromhex(latest.checksum)
        assert RepoLatest.parse_data(latest.data) == latest.info

    def test_latest_record_matches_a_copy(self, fs, run_dir):
        """A copy of the barrier is compared by its values, not by its bytes."""
        gen = PackFlow(make_repo(VERSIONS))
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))
        latest = gen.latest

        assert latest.barrier_matches(latest.data)
        assert not latest.barrier_matches(b'c2' + bytes.fromhex(latest.checksum))
        assert not latest.barrier_matches(b'c3' + b'\x00' * 20)
        # a file that cannot be read as a barrier is not this one
        assert not latest.barrier_matches(b'c3')
        assert not latest.barrier_matches(b'')

    def test_run_without_pack_fails(self, fs, run_dir):
        """The barrier is not written from packs that were not generated."""
        gen = PackFlow(make_repo(VERSIONS))
        with pytest.raises(RuntimeError, match='RepoPack.run\\(\\) must be called'):
            gen.latest.run()
        # a record whose packs were not built has no values to hand out either
        with pytest.raises(RuntimeError, match='RepoPack.run\\(\\) must be called'):
            gen.latest.info

    def test_commit_requires_run(self, fs, run_dir):
        """commit() before run() cannot publish a stale or partial version."""
        gen = PackFlow(make_repo(VERSIONS))
        with pytest.raises(RuntimeError, match='run\\(\\) must be called'):
            gen.commit()

    def test_single_commit(self, fs, run_dir):
        """A repo of a single commit has the full pack only, no update pack."""
        repo = make_repo({'c1': VERSIONS['c1']})
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(folder, 'c1', ()) + commit_log(folder, 'c1', 2)
        assert capture.concat() == expected

        assert join_path(run_dir, PACK_ROOT, 'latest.pack').isfile()
        assert list(join_path(run_dir, PACK_ROOT, 'c1').iter_filenames()) == ['full.pack']

    def test_lookback_window(self, fs, run_dir):
        """Only the commits of the lookback window have an update pack."""
        repo = make_repo(VERSIONS)
        config = PackRepoModel(
            Repo=CONFIG.Repo, Lookback=LookbackConfig(MaxCommitCount=2, MaxCommitDay=0))
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo, config).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2',))

        # the latest commit counts into MaxCommitCount, so c2 is the only
        # lookback version and c1 has no update pack
        assert join_path(run_dir, PACK_ROOT, 'c3', 'update_c2.pack').isfile()
        assert not join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack').isfile()

    def test_stale_folders_removed(self, fs, run_dir):
        """commit() removes the older folders, run() only writes the new packs."""
        repo = make_repo(VERSIONS)
        gen = PackFlow(repo)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            gen.run()
            gen.commit()
        expected = pack_run_log(folder, 'c3', ('c2', 'c1')) + commit_log(folder, 'c3', 4)
        assert capture.concat() == expected
        assert join_path(run_dir, PACK_ROOT, 'c3').isdir()
        # a folder of an earlier run that no latest.pack links anymore
        fs.create_file(join_path(run_dir, PACK_ROOT, 'stale', 'full.pack'), contents=b'x')

        # a new commit is pushed to the branch
        push_commit(repo, 'c4', VERSIONS['c3'], parents=['c3'], author_time=4)
        gen = PackFlow(repo)
        with logger.mock_capture_writer() as capture:
            gen.run()
        expected = pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c4', ('c3', 'c2', 'c1'))
        assert capture.concat() == expected
        assert join_path(run_dir, PACK_ROOT, 'c4', 'full.pack').isfile()
        assert join_path(run_dir, PACK_ROOT, 'c3').isdir()
        assert join_path(run_dir, PACK_ROOT, 'stale').isdir()

        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            gen.commit()
        expected = (
            f'INFO | Writing latest info: version=c4, "{folder}/latest.pack"\n'
            'INFO |   DEL     1/6              packrepo/c3/full.pack\n'
            'INFO |   DEL     2/6              packrepo/c3/update_c1.pack\n'
            'INFO |   DEL     3/6              packrepo/c3/update_c2.pack\n'
            'INFO |   DEL     4/6              packrepo/c3  folder\n'
            'INFO |   DEL     5/6              packrepo/stale/full.pack\n'
            'INFO |   DEL     6/6              packrepo/stale  folder\n'
            'INFO | Cleaned up "Author_Repo_master": 5 files kept, 6 removed\n'
        )
        assert capture.concat() == expected

        # only the folder of the latest commit is kept
        assert list(join_path(run_dir, PACK_ROOT).iter_foldernames()) == ['c4']
        assert join_path(run_dir, PACK_ROOT, 'c4', 'full.pack').isfile()
        assert join_path(run_dir, PACK_ROOT, 'c4', 'update_c3.pack').isfile()
        assert not join_path(run_dir, PACK_ROOT, 'c3').isdir()
        assert not join_path(run_dir, PACK_ROOT, 'stale').isdir()
        # and latest.pack points at the new version
        info = LatestInfo.parse(file_read_bytes(join_path(run_dir, PACK_ROOT, 'latest.pack')))
        assert info.version == 'c4'

    def test_stale_folder_removal_is_best_effort(self, fs, run_dir, monkeypatch):
        """A stale folder that cannot be removed does not fail the generation."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(folder, 'c3', ('c2', 'c1')) + commit_log(folder, 'c3', 4)
        assert capture.concat() == expected
        push_commit(repo, 'c4', VERSIONS['c3'], parents=['c3'], author_time=4)
        stale = join_path(run_dir, PACK_ROOT, 'c3')

        def fail(folder):
            return False

        monkeypatch.setattr(cleanup, 'folder_rmtree_empty', fail)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        # the report of the version, then the one folder the filesystem refuses
        # to remove: the run keeps publishing and leaves it to the next run
        packs = join_path(run_dir, PACK_ROOT)
        assert capture.concat() == f"""\
INFO | Generating packs of "Author_Repo_master": 4 versions, latest=c4
INFO | Writing full pack: "{join_path(packs, 'c4', 'full.pack')}"
INFO | [1/3] Packing update pack from c3
INFO | Writing update pack: c3 -> c4, "{join_path(packs, 'c4', 'update_c3.pack')}"
INFO | [2/3] Packing update pack from c2
INFO | Writing update pack: c2 -> c4, "{join_path(packs, 'c4', 'update_c2.pack')}"
INFO | [3/3] Packing update pack from c1
INFO | Writing update pack: c1 -> c4, "{join_path(packs, 'c4', 'update_c1.pack')}"
INFO | Packs of "Author_Repo_master" generated, latest=c4
INFO | Writing latest info: version=c4, "{join_path(packs, 'latest.pack')}"
INFO |   DEL     1/4              packrepo/c3/full.pack
INFO |   DEL     2/4              packrepo/c3/update_c1.pack
INFO |   DEL     3/4              packrepo/c3/update_c2.pack
INFO |   DEL     4/4              packrepo/c3  folder
WARNING | Failed to remove stale folder "packrepo/c3"
INFO | Cleaned up "Author_Repo_master": 5 files kept, 3 removed, 1 left to the next run
"""
        # the new version is published, the stale folder is left to the next run
        assert join_path(run_dir, PACK_ROOT, 'c4', 'full.pack').isfile()
        assert stale.isdir()
        info = LatestInfo.parse(file_read_bytes(join_path(run_dir, PACK_ROOT, 'latest.pack')))
        assert info.version == 'c4'

    def test_failed_run_keeps_latest_pack(self, fs, run_dir, monkeypatch):
        """A failed generation does not publish the partial version."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(folder, 'c3', ('c2', 'c1')) + commit_log(folder, 'c3', 4)
        assert capture.concat() == expected
        before = file_read_bytes(join_path(run_dir, PACK_ROOT, 'latest.pack'))

        # a new commit arrives, but building its update packs fails
        push_commit(repo, 'c4', VERSIONS['c3'], parents=['c3'], author_time=4)

        def fail(self, pack):
            raise RuntimeError('pack build failed')

        monkeypatch.setattr(RepoPack, '_write_update_packs', fail)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(RuntimeError):
                PackFlow(repo).run()
        assert capture.concat() == f"""\
INFO | Generating packs of "Author_Repo_master": 4 versions, latest=c4
INFO | Writing full pack: "{folder}/c4/full.pack"
"""

        # latest.pack still points at the old version and its folder is kept,
        # the clients are not switched to the partial version
        assert file_read_bytes(join_path(run_dir, PACK_ROOT, 'latest.pack')) == before
        assert join_path(run_dir, PACK_ROOT, 'c3', 'full.pack').isfile()


class TestPlan:
    """The report of a run: every pack of the version, kept or to be written."""

    def test_a_cold_version(self, fs, run_dir):
        """A version with nothing on the disk is planned as written, one line a pack."""
        base = RepoBase(make_repo(VERSIONS), CONFIG)
        out = RepoPack(base, FakeDepGen({}))

        with logger.mock_capture_writer() as capture:
            kept, missing = out.plan()

        files = [
            out.full_pack_file,
            out.version_folder.joinpath('update_c2.pack'),
            out.version_folder.joinpath('update_c1.pack'),
        ]
        assert kept == []
        assert missing == [str(file) for file in files]
        assert capture.concat() == f"""\
INFO | Plan of the packs of "Author_Repo_master": 3 versions, latest=c3
INFO | Would write full pack: "{files[0]}"
INFO | [1/2] Would pack update pack from c2
INFO | Would write update pack: c2 -> c3, "{files[1]}"
INFO | [2/2] Would pack update pack from c1
INFO | Would write update pack: c1 -> c3, "{files[2]}"
INFO | Plan of the packs of "Author_Repo_master": 0 kept, 3 to write
"""
        assert base.cleanup.touched() == set()

    def test_a_warm_version(self, fs, run_dir):
        """A pack of the run before is planned as kept, with the check a run makes."""
        base = RepoBase(make_repo(VERSIONS), CONFIG)
        out = RepoPack(base, FakeDepGen({}))
        with logger.mock_capture_writer() as capture:
            out.run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))
        files = [
            out.full_pack_file,
            out.version_folder.joinpath('update_c2.pack'),
            out.version_folder.joinpath('update_c1.pack'),
        ]

        with logger.mock_capture_writer() as capture:
            kept, missing = out.plan()

        assert kept == [str(file) for file in files]
        assert missing == []
        assert capture.concat() == f"""\
INFO | Plan of the packs of "Author_Repo_master": 3 versions, latest=c3
INFO | Full pack exists, skipped: "{files[0]}"
INFO | [1/2] Update pack exists, skipped: "{files[1]}"
INFO | [2/2] Update pack exists, skipped: "{files[2]}"
INFO | Plan of the packs of "Author_Repo_master": 3 kept, 0 to write
"""

    def test_a_pending_dependency_channel(self, fs, run_dir):
        """A channel without a target pack makes every pack of the version written.

        The packdep record of the version is written from the packs the run
        builds, so a channel the run has to build means the record is not known
        yet and every pack that carries it is written again.
        """
        base = RepoBase(make_repo(VERSIONS), CONFIG)
        out = RepoPack(base, FakeDepGen({}))
        with logger.mock_capture_writer() as capture:
            out.run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))
        files = [
            out.full_pack_file,
            out.version_folder.joinpath('update_c2.pack'),
            out.version_folder.joinpath('update_c1.pack'),
        ]

        with logger.mock_capture_writer() as capture:
            kept, missing = out.plan(pending=['httpx'])

        assert kept == []
        assert missing == [str(file) for file in files]
        assert capture.concat() == f"""\
INFO | Plan of the packs of "Author_Repo_master": 3 versions, latest=c3
INFO | The dependency snapshot is not final, the channels httpx have no target full pack on the disk: every pack of the version is planned as written
INFO | Would write full pack: "{files[0]}"
INFO | [1/2] Would pack update pack from c2
INFO | Would write update pack: c2 -> c3, "{files[1]}"
INFO | [2/2] Would pack update pack from c1
INFO | Would write update pack: c1 -> c3, "{files[2]}"
INFO | Plan of the packs of "Author_Repo_master": 0 kept, 3 to write
"""


class TestExistingPacks:
    """The packs of an earlier run are kept, latest.pack is written again."""

    def test_existing_packs_are_kept(self, fs, run_dir, monkeypatch):
        """A complete output folder is kept as it is: nothing is built again."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(folder, 'c3', ('c2', 'c1')) + commit_log(folder, 'c3', 4)
        assert capture.concat() == expected
        tree = read_tree(join_path(run_dir, PACK_ROOT))

        # no pack of the version may be built again: the encoder of the
        # second run fails the test when it is constructed, and the writes
        # are collected
        class NoPackUpdate:
            def __init__(self, *args, **kwargs):
                raise AssertionError('the pack of the version must not be built again')

        written = []
        monkeypatch.setattr(repo_pack, 'PackUpdate', NoPackUpdate)
        monkeypatch.setattr(
            repo_pack, 'atomic_write_stream', lambda file, data: written.append(str(file)))
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(
            folder, 'c3', ('c2', 'c1'), full='skip', updates={'c2': 'skip', 'c1': 'skip'})
        expected += commit_log(folder, 'c3', 4)
        assert capture.concat() == expected

        assert written == []
        # latest.pack is written again, from the checksum of the kept full
        # pack: the file is the same as the one of the first run
        assert read_tree(join_path(run_dir, PACK_ROOT)) == tree

    def test_latest_pack_is_written_again(self, fs, run_dir):
        """latest.pack is written on every commit, from the checksum of the kept full pack."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(folder, 'c3', ('c2', 'c1')) + commit_log(folder, 'c3', 4)
        assert capture.concat() == expected
        latest = join_path(run_dir, PACK_ROOT, 'latest.pack')
        data = file_read_bytes(latest)
        os.remove(latest)

        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(
            folder, 'c3', ('c2', 'c1'), full='skip', updates={'c2': 'skip', 'c1': 'skip'})
        expected += commit_log(folder, 'c3', 4)
        assert capture.concat() == expected

        assert file_read_bytes(latest) == data

    def test_missing_pack_is_built_again(self, fs, run_dir, monkeypatch):
        """Only the pack that is missing is built again."""
        repo = make_repo(VERSIONS)
        folder = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(folder, 'c3', ('c2', 'c1'))
        target = join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack')
        data = file_read_bytes(target)
        os.remove(target)

        # the lookback version of every pack that is built, in the order of the run
        built = []
        real_pack_update = repo_pack.PackUpdate

        class CountingPackUpdate:
            def __init__(self, pack, old, **kwargs):
                built.append(old)
                self.update = real_pack_update(pack, old, **kwargs)

            def iter_pack_data(self):
                return self.update.iter_pack_data()

        monkeypatch.setattr(repo_pack, 'PackUpdate', CountingPackUpdate)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        expected = pack_run_log(folder, 'c3', ('c2', 'c1'), full='skip', updates={'c2': 'skip'})
        assert capture.concat() == expected

        assert built == ['c1']
        assert file_read_bytes(target) == data

    def test_pack_of_another_format_is_written_again(self, fs, run_dir):
        """A pack of another pack format is not kept: a version folder mixes no formats."""
        repo = make_repo(VERSIONS)
        packs = join_path(run_dir, PACK_ROOT)
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(packs, 'c3', ('c2', 'c1')) + commit_log(packs, 'c3', 4)
        assert capture.concat() == expected

        folder = join_path(run_dir, PACK_ROOT, 'c3')
        names = ('full.pack', 'update_c1.pack', 'update_c2.pack')
        for name in names:
            file = folder.joinpath(name)
            data = bytearray(file_read_bytes(file))
            # the pack version is the single byte behind b'PACK'
            data[4] = 1
            atomic_write(file, bytes(data))

        warning = (
            'WARNING | Existing pack is not the pack of this version, writing it again: "{path}"'
        )
        with logger.mock_capture_writer() as capture:
            generate(repo)
        expected = pack_run_log(
            packs, 'c3', ('c2', 'c1'),
            full=(warning,), updates={'c2': (warning,), 'c1': (warning,)})
        expected += commit_log(packs, 'c3', 4)
        assert capture.concat() == expected

        for name in names:
            assert file_read_bytes(folder.joinpath(name))[4] == 0
        # latest.pack is built from the full pack this run wrote
        info = LatestInfo.parse(file_read_bytes(join_path(run_dir, PACK_ROOT, 'latest.pack')))
        full = PackDecodeBase(file_read_bytes(folder.joinpath('full.pack')))
        assert info.checksum == full.index_checksum

    def test_pack_that_is_not_a_pack_is_written_again(self, fs, run_dir):
        """A kept file that cannot be read as a pack is overwritten, the run goes on."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))
        file = join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack')
        atomic_write(file, b'NOPE' + b'\x00' * 60)

        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()

        assert capture.concat() == f"""\
INFO | Generating packs of "Author_Repo_master": 3 versions, latest=c3
INFO | Full pack exists, skipped: "{run_dir}/pack/Author_Repo_master/packrepo/c3/full.pack"
INFO | [1/2] Update pack exists, skipped: "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c2.pack"
WARNING | Failed to read the existing pack, writing it again: Failed to read the pack: not a pack file: b'NOPE', "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c1.pack"
INFO | [2/2] Packing update pack from c1
INFO | Writing update pack: c1 -> c3, "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c1.pack"
INFO | Packs of "Author_Repo_master" generated, latest=c3
"""
        decoder = PackDecodeBase(file_read_bytes(file))
        decoder.validate()
        assert decoder.old_version == 'c1'

    def test_pack_of_another_version_is_written_again(self, fs, run_dir):
        """A pack of another version pair is not kept, a version folder mixes no versions."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))
        # the update pack of c2, put at the path of the update pack of c1
        source = join_path(run_dir, PACK_ROOT, 'c3', 'update_c2.pack')
        file = join_path(run_dir, PACK_ROOT, 'c3', 'update_c1.pack')
        atomic_write(file, file_read_bytes(source))

        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()

        assert capture.concat() == f"""\
INFO | Generating packs of "Author_Repo_master": 3 versions, latest=c3
INFO | Full pack exists, skipped: "{run_dir}/pack/Author_Repo_master/packrepo/c3/full.pack"
INFO | [1/2] Update pack exists, skipped: "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c2.pack"
WARNING | Existing pack is not the pack of this version, writing it again: "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c1.pack"
INFO | [2/2] Packing update pack from c1
INFO | Writing update pack: c1 -> c3, "{run_dir}/pack/Author_Repo_master/packrepo/c3/update_c1.pack"
INFO | Packs of "Author_Repo_master" generated, latest=c3
"""
        decoder = PackDecodeBase(file_read_bytes(file))
        decoder.validate()
        assert decoder.old_version == 'c1'


class TestUpdateApplies:
    """The generated update packs upgrade an unpacked old version."""

    @pytest.mark.trio
    async def test_update_applies(self, fs, run_dir, monkeypatch):
        """The update pack upgrades the old tree to the tree of the full pack."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))

        # the tree of the generated full pack, the expected result of the update
        full = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')))
        expected = expected_tree(full)

        # the client that has been running the old version
        client = make_client(monkeypatch, fs)
        with logger.mock_capture_writer() as capture:
            await UnpackJob(b''.join(PackFull(repo, 'c2').iter_pack_data())).run()
        assert capture.concat() == unpack_log(client)
        old_tree = read_tree(client)
        assert 'docs/notes.txt' in old_tree
        assert 'docs/guide.txt' not in old_tree

        # apply the update pack generated by the server
        update = file_read_bytes(join_path(run_dir, PACK_ROOT, 'c3', 'update_c2.pack'))
        job = UpdateJob(update)
        with logger.mock_capture_writer() as capture:
            assert await job.run()
        assert capture.concat() == update_log(client)
        assert job.error == []
        assert read_tree(client) == expected
        assert not client.joinpath('.pack/workspace').exists()

    @pytest.mark.trio
    async def test_update_from_every_lookback(self, fs, run_dir, monkeypatch):
        """Every lookback version can be updated to the latest one."""
        repo = make_repo(VERSIONS)
        with logger.mock_capture_writer() as capture:
            PackFlow(repo).run()
        assert capture.concat() == pack_run_log(
            join_path(run_dir, PACK_ROOT), 'c3', ('c2', 'c1'))
        full = PackDecodeBase(file_read_bytes(
            join_path(run_dir, PACK_ROOT, 'c3', 'full.pack')))
        expected = expected_tree(full)

        for index, old in enumerate(('c1', 'c2')):
            client = make_client(monkeypatch, fs, f'client_{index}')
            with logger.mock_capture_writer() as capture:
                await UnpackJob(b''.join(PackFull(repo, old).iter_pack_data())).run()
            assert capture.concat() == unpack_log(client)
            update = file_read_bytes(join_path(run_dir, PACK_ROOT, 'c3', f'update_{old}.pack'))
            job = UpdateJob(update)
            with logger.mock_capture_writer() as capture:
                assert await job.run()
            assert capture.concat() == update_log(client)
            assert job.error == []
            assert read_tree(client) == expected
