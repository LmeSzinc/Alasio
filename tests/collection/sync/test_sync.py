"""
Tests for alasio.collection.sync.sync.
"""
import errno
import hashlib
import os
import threading

import pytest

import alasio.collection.sync.sync as sync_module
from alasio.base.image.imfile import ImageBroken
from alasio.collection.base import CollectionPathError
from alasio.collection.sync.folder import CollectionFolder
from alasio.collection.sync.image import CollectionImage
from alasio.collection.sync.sync import CollectionSync
from alasio.collection.sync.tsvfile import ImageStat
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_read_text
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

SHA1_OLD = 'a' * 40
SHA1_TEMP = 'b' * 40

IMAGES_DIR = PathStr.new(__file__).uppath().joinpath('images')
# MockGitRepo normalizes line endings with the builtin list of the project
GITATTRIBUTES = atomic_read_bytes(env.ALASIO_ROOT.joinpath('.gitattributes'))


def read_fixture(name):
    """
    Read one sample image from the images folder at import time

    Args:
        name (str): File name of the sample

    Returns:
        bytes: File content
    """
    with open(IMAGES_DIR.joinpath(name), 'rb') as f:
        return f.read()


FIXTURES = {
    name: read_fixture(name)
    for name in (
        'rgb.png',
        'rgb.webp',
        'palette.png',
        'truncated.png',
    )
}


@pytest.fixture
def project(fs):
    """
    The repository root on the in-memory filesystem

    Returns:
        PathStr: Absolute path of the repository root
    """
    root = PathStr.new(fs.root_dir.path).joinpath('project')
    fs.create_dir(root)
    return root


@pytest.fixture
def repo(fs, project):
    """
    Mock repository rooted at the project folder

    Returns:
        MockGitRepo: Repository whose path is the project root
    """
    fs.create_file(env.ALASIO_ROOT.joinpath('.gitattributes'), contents=GITATTRIBUTES)
    return MockGitRepo(str(project))


@pytest.fixture
def make_sync(project, repo):
    """
    Build a CollectionSync running on the mock repository

    Args:
        project (PathStr): Repository root of the fake filesystem
        repo (MockGitRepo): Repository the sync reads and writes

    Returns:
        callable: Factory that returns a CollectionSync of the mod at the
            project root, or at a mod root of its own
    """

    def factory(mod_root=project, path_collection='collection'):
        entry = ModEntry(str(mod_root), data=ModEntryModel.build(
            name='test', path_collection=path_collection))
        return CollectionSync(repo, entry)

    return factory


def register_head_manifests(repo, manifests):
    """
    Register one HEAD commit carrying the given manifest files

    Args:
        repo (MockGitRepo): Repository to register into
        manifests (dict[str, str]): Relative repo path to manifest text
    """
    commit = 'c1'
    for path, content in manifests.items():
        repo.register_file(commit, path, content.encode('utf-8'))
    repo.register_commit(commit, message='init')
    repo.register_head(commit)


def stat_of(file):
    """
    Build the ImageStat expected for a file on the fake filesystem

    Args:
        file (PathStr): Absolute path of the file

    Returns:
        ImageStat: Size and sha1 computed from the file content
    """
    data = atomic_read_bytes(file)
    return ImageStat(sha1=hashlib.sha1(data).hexdigest(), size=len(data), file=file.name)


class TestConstructor:
    """Tests for CollectionSync construction and lazy attributes"""

    def test_root_and_repo(self, project, repo):
        """The tree is the declared folder of the mod inside the repository"""
        entry = ModEntry(str(project), data=ModEntryModel.build(name='test'))
        sync = CollectionSync(repo, entry)

        assert sync.folder == project.joinpath('collection')
        assert sync.prefix == 'collection'
        assert sync.repo is repo
        assert sync.collection.repo is repo
        assert sync.collection.path == PathStr('collection')
        assert sync.collection.folder == project.joinpath('collection')
        assert sync.collection.manifest_file == project.joinpath('collection/manifest.tsv')

    def test_entry_without_location(self, repo):
        """A sync reads and writes the working tree, an entry without one is refused"""
        entry = ModEntry.from_source('Mod:\n  name: test\n')
        with pytest.raises(CollectionPathError, match='carries no location'):
            CollectionSync(repo, entry)

    def test_repo_and_collection_are_cached(self, make_sync):
        """repo and collection are built once per CollectionSync"""
        sync = make_sync()
        repo = sync.repo
        collection = sync.collection
        assert sync.repo is repo
        assert sync.collection is collection

    def test_pool_size(self):
        """The sync pool has the configured number of workers"""
        assert sync_module.WORKERS == 4
        assert sync_module.SYNC_POOL.pool_size == sync_module.WORKERS


class TestScan:
    """Tests for CollectionSync.scan()"""

    def test_scan_recursive(self, fs, project, make_sync):
        """The whole collection tree is scanned, images and folders at every level"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(project.joinpath('collection/combat/boss/b.png'), contents=FIXTURES['palette.png'])
        fs.create_file(project.joinpath('collection/map/c.webp'), contents=FIXTURES['rgb.webp'])
        fs.create_dir(project.joinpath('collection/empty'))

        sync.scan()

        root = sync.collection
        assert root.path == PathStr('collection')
        assert root.images == {}
        assert sorted(root.folders) == ['combat', 'empty', 'map']

        combat = root.folders['combat']
        assert sorted(combat.images) == ['a.png']
        assert isinstance(combat.images['a.png'], CollectionImage)
        assert combat.images['a.png'].file == project.joinpath('collection/combat/a.png')
        assert list(combat.folders) == ['boss']

        boss = combat.folders['boss']
        assert boss.path == PathStr('collection/combat/boss')
        assert sorted(boss.images) == ['b.png']
        assert boss.images['b.png'].file == project.joinpath('collection/combat/boss/b.png')
        assert boss.folders == {}

        map_folder = root.folders['map']
        assert sorted(map_folder.images) == ['c.webp']
        assert map_folder.images['c.webp'].file == project.joinpath('collection/map/c.webp')

        empty = root.folders['empty']
        assert empty.images == {}
        assert empty.folders == {}

        assert {folder.path for folder in sync._iter_folders()} == {
            PathStr('collection'),
            PathStr('collection/combat'),
            PathStr('collection/combat/boss'),
            PathStr('collection/map'),
            PathStr('collection/empty'),
        }

    def test_scan_lists_each_folder_once(self, fs, project, make_sync, monkeypatch):
        """Every folder of the tree is listed with one os.scandir() call"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/boss/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(project.joinpath('collection/map/b.png'), contents=FIXTURES['rgb.png'])
        calls = []
        original = os.scandir

        def counting_scandir(path):
            calls.append(path)
            return original(path)

        monkeypatch.setattr(os, 'scandir', counting_scandir)
        sync.scan()

        expected = [
            project.joinpath('collection'),
            project.joinpath('collection/combat'),
            project.joinpath('collection/combat/boss'),
            project.joinpath('collection/map'),
        ]
        assert sorted(calls) == sorted(expected)
        assert len(calls) == len(set(calls))

    def test_scan_missing_collection(self, make_sync):
        """A repository without a collection folder scans to an empty tree"""
        sync = make_sync()
        sync.scan()
        assert sync.collection.images == {}
        assert sync.collection.folders == {}
        assert list(sync._iter_folders()) == [sync.collection]


class TestSync:
    """Tests for CollectionSync.sync()"""

    def test_sync_writes_all_folders(self, fs, project, make_sync):
        """Every folder writes its WebP files and manifest.tsv"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(project.joinpath('collection/combat/boss/b.png'), contents=FIXTURES['palette.png'])
        fs.create_file(project.joinpath('collection/map/c.webp'), contents=FIXTURES['rgb.webp'])

        sync.scan()
        sync.sync()

        combat = sync.collection.folders['combat']
        boss = combat.folders['boss']
        map_folder = sync.collection.folders['map']
        combat_webp = combat.folder.joinpath('a.webp')
        boss_webp = boss.folder.joinpath('b.webp')
        map_webp = map_folder.folder.joinpath('c.webp')
        assert atomic_read_bytes(combat_webp)[:4] == b'RIFF'
        assert atomic_read_bytes(boss_webp)[:4] == b'RIFF'
        assert combat.manifest.rows == {'a.webp': stat_of(combat_webp)}
        assert boss.manifest.rows == {'b.webp': stat_of(boss_webp)}
        assert map_folder.manifest.rows == {'c.webp': stat_of(map_webp)}
        assert sorted(os.listdir(combat.folder)) == ['a.png', 'a.webp', 'boss', 'manifest.tsv']
        assert sorted(os.listdir(boss.folder)) == ['b.png', 'b.webp', 'manifest.tsv']
        assert sorted(os.listdir(map_folder.folder)) == ['c.webp', 'manifest.tsv']
        # The root folder has no images and no manifest, so it is left untouched
        assert not project.joinpath('collection/manifest.tsv').exists()

    def test_sync_keeps_head_rows(self, fs, project, repo, make_sync):
        """Old HEAD rows are kept and temporary workspace rows are dropped in every folder"""
        head_content = f'{SHA1_OLD}\t10\told.webp\n'
        workspace_content = (
            f'{SHA1_OLD}\t10\told.webp\n'
            f'{SHA1_TEMP}\t20\ttemp.webp\n'
        )
        register_head_manifests(repo, {
            'collection/combat/manifest.tsv': head_content,
            'collection/map/manifest.tsv': head_content,
        })
        fs.create_file(project.joinpath('collection/combat/manifest.tsv'), contents=workspace_content)
        fs.create_file(project.joinpath('collection/map/manifest.tsv'), contents=workspace_content)
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])

        sync = make_sync()
        sync.scan()
        sync.sync()

        combat = sync.collection.folders['combat']
        map_folder = sync.collection.folders['map']
        combat_webp = combat.folder.joinpath('a.webp')
        combat_stat = stat_of(combat_webp)
        assert combat.manifest.rows == {
            'a.webp': combat_stat,
            'old.webp': ImageStat(sha1=SHA1_OLD, size=10, file='old.webp'),
        }
        assert atomic_read_text(combat.manifest_file) == (
            f'{combat_stat.sha1}\t{combat_stat.size}\ta.webp\n'
            f'{SHA1_OLD}\t10\told.webp\n'
        )
        assert map_folder.manifest.rows == {
            'old.webp': ImageStat(sha1=SHA1_OLD, size=10, file='old.webp'),
        }
        assert atomic_read_text(map_folder.manifest_file) == head_content

    def test_sync_raises_and_waits_for_all_folders(self, fs, project, make_sync):
        """A broken image raises after every folder job has finished"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(project.joinpath('collection/map/truncated.png'), contents=FIXTURES['truncated.png'])

        sync.scan()
        with pytest.raises(ImageBroken):
            sync.sync()

        combat = sync.collection.folders['combat']
        map_folder = sync.collection.folders['map']
        combat_webp = combat.folder.joinpath('a.webp')
        assert combat.manifest.rows == {'a.webp': stat_of(combat_webp)}
        assert not map_folder.manifest_file.exists()

    def test_sync_submits_each_folder_to_pool(self, fs, project, make_sync, monkeypatch):
        """Every folder sync is submitted to the sync pool and waited for"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(project.joinpath('collection/map/b.png'), contents=FIXTURES['rgb.png'])
        sync.scan()
        submitted = []
        waited = []

        class DummyJob:
            def __init__(self, func):
                self.func = func

            def get(self):
                waited.append(self.func)
                return None

        class FakePool:
            def start_thread_soon(self, func, *args, **kwargs):
                submitted.append(func)
                return DummyJob(func)

        monkeypatch.setattr(sync_module, 'SYNC_POOL', FakePool())
        sync.sync()

        folders = list(sync._iter_folders())
        assert len(folders) == 3
        assert [func.__self__.path for func in submitted] == [folder.path for folder in folders]
        assert [func.__self__.path for func in waited] == [folder.path for folder in folders]

    def test_sync_runs_folders_concurrently(self, fs, project, make_sync, monkeypatch):
        """Folder sync jobs run on different threads of the pool at the same time"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(project.joinpath('collection/map/b.png'), contents=FIXTURES['rgb.png'])
        sync.scan()
        folders = list(sync._iter_folders())
        barrier = threading.Barrier(len(folders), timeout=5)
        lock = threading.Lock()
        seen = []

        def fake_sync(folder):
            with lock:
                seen.append((folder.path, threading.get_ident()))
            barrier.wait()

        monkeypatch.setattr(CollectionFolder, 'sync', fake_sync)
        sync.sync()

        assert sorted(path for path, _ in seen) == sorted(folder.path for folder in folders)
        assert len({ident for _, ident in seen}) == len(folders)


class TestNoHead:
    """Tests for CollectionSync on a repository without a HEAD commit"""

    def test_sync_without_head(self, fs, project, make_sync):
        """A repository without HEAD behaves as one without a HEAD manifest"""
        sync = make_sync()
        fs.create_file(project.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])

        sync.scan()
        sync.sync()

        assert sync.repo.head_get() == ''
        combat = sync.collection.folders['combat']
        combat_webp = combat.folder.joinpath('a.webp')
        assert combat.manifest.rows == {'a.webp': stat_of(combat_webp)}
        assert sorted(os.listdir(combat.folder)) == ['a.png', 'a.webp', 'manifest.tsv']

    def test_sync_without_head_manifest_does_not_keep_missing_row(self, fs, project):
        """Without HEAD a missing local row is dropped instead of raising"""
        class NotADirectoryRepo:
            path = str(project)

            def head_get(self):
                # On POSIX a .git file (worktree or submodule) raises ENOTDIR
                # when the HEAD file is read below it
                raise NotADirectoryError(errno.ENOTDIR, 'Not a directory', f'{self.path}/.git/HEAD')

        entry = ModEntry(str(project), data=ModEntryModel.build(name='test'))
        sync = CollectionSync(NotADirectoryRepo(), entry)
        fs.create_file(project.joinpath('collection/combat/manifest.tsv'), contents=f'{SHA1_TEMP}\t20\ttemp.webp\n')

        sync.scan()
        sync.sync()

        combat = sync.collection.folders['combat']
        assert combat.manifest.rows == {}
        assert atomic_read_text(combat.manifest_file) == ''


class TestNestedMod:
    """The collection tree of a mod that is a subfolder of its repository"""

    def test_sync_writes_the_tree_of_the_mod(self, fs, project, repo, make_sync):
        """The tree is the collection folder of the mod, not one at the repository root"""
        mod_root = project.joinpath('ExampleMod')
        fs.create_dir(mod_root)
        head_content = f'{SHA1_OLD}\t10\told.webp\n'
        register_head_manifests(repo, {'ExampleMod/collection/combat/manifest.tsv': head_content})
        workspace_content = f'{SHA1_OLD}\t10\told.webp\n{SHA1_TEMP}\t20\ttemp.webp\n'
        fs.create_file(mod_root.joinpath('collection/combat/manifest.tsv'), contents=workspace_content)
        fs.create_file(mod_root.joinpath('collection/combat/a.png'), contents=FIXTURES['rgb.png'])
        sync = make_sync(mod_root=mod_root)

        assert sync.prefix == 'ExampleMod/collection'
        assert sync.folder == mod_root.joinpath('collection')

        sync.scan()
        sync.sync()

        combat = sync.collection.folders['combat']
        combat_webp = combat.folder.joinpath('a.webp')
        assert combat.path == PathStr('ExampleMod/collection/combat')
        assert combat.manifest.rows == {
            'a.webp': stat_of(combat_webp),
            'old.webp': ImageStat(sha1=SHA1_OLD, size=10, file='old.webp'),
        }
        assert not project.joinpath('collection').exists()

    def test_declared_folder_name(self, fs, project, make_sync):
        """The collection folder is the one the entry declares"""
        sync = make_sync(path_collection='shots')
        fs.create_file(project.joinpath('shots/combat/a.png'), contents=FIXTURES['rgb.png'])

        sync.scan()
        sync.sync()

        assert sync.prefix == 'shots'
        combat = sync.collection.folders['combat']
        assert combat.manifest.rows == {'a.webp': stat_of(combat.folder.joinpath('a.webp'))}
