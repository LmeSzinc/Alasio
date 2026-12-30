"""
Tests for alasio.collection.sync.folder.
"""
import hashlib
import os

import pytest

import alasio.collection.sync.image as image_module
from alasio.collection.sync.folder import CollectionFolder
from alasio.collection.sync.image import CollectionImage
from alasio.collection.sync.tsvfile import ImageStat, TsvFile
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_read_text
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

SHA1_OLD = 'a' * 40
SHA1_TEMP = 'b' * 40
SHA1_STALE = 'f' * 40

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
        'rgb.jpg',
        'rgb.webp',
        'palette.png',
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
def folder(fs, project, repo):
    """
    CollectionFolder of collection/combat with its directory created

    Returns:
        CollectionFolder: Folder object under test
    """
    path = PathStr('collection/combat')
    fs.create_dir(project.joinpath(path))
    return CollectionFolder(repo, path)


def register_head_manifest(repo, folder, content):
    """
    Register a HEAD commit carrying a manifest.tsv for the folder

    Args:
        repo (MockGitRepo): Repository to register into
        folder (CollectionFolder): Folder whose manifest is registered
        content (str): Manifest text at HEAD
    """
    commit = 'c1'
    path = str(folder.path.joinpath('manifest.tsv'))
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
    """Tests for CollectionFolder path resolution and initial state"""

    def test_attributes(self, project, repo):
        """The folder resolves its absolute path from the repository root"""
        folder = CollectionFolder(repo, PathStr('collection/combat'))
        assert folder.repo is repo
        assert folder.path == PathStr('collection/combat')
        assert folder.root == project
        assert folder.folder == project.joinpath('collection/combat')
        assert folder.manifest_file == project.joinpath('collection/combat/manifest.tsv')
        assert folder.images == {}
        assert folder.folders == {}
        assert repr(folder) == 'CollectionFolder(path="collection/combat")'


class TestManifest:
    """Tests for the cached manifest property"""

    def test_missing_manifest(self, folder):
        """A missing manifest.tsv gives a TsvFile with empty rows"""
        manifest = folder.manifest
        assert isinstance(manifest, TsvFile)
        assert manifest.file == folder.manifest_file
        assert manifest.rows == {}

    def test_manifest_rows(self, fs, folder):
        """The manifest is read from manifest.tsv in the folder"""
        content = f'{SHA1_OLD}\t10\ta.webp\n'
        fs.create_file(folder.manifest_file, contents=content)

        manifest = folder.manifest

        assert manifest.rows == {'a.webp': ImageStat(sha1=SHA1_OLD, size=10, file='a.webp')}
        assert atomic_read_text(folder.manifest_file) == content

    def test_manifest_is_cached(self, fs, folder):
        """The manifest is loaded once and cached on the folder"""
        fs.create_file(folder.manifest_file, contents=f'{SHA1_OLD}\t10\ta.webp\n')
        manifest = folder.manifest

        fs.remove(folder.manifest_file)
        fs.create_file(folder.manifest_file, contents=f'{SHA1_TEMP}\t20\tb.webp\n')

        assert folder.manifest is manifest
        assert folder.manifest.rows == {'a.webp': ImageStat(sha1=SHA1_OLD, size=10, file='a.webp')}


class TestScan:
    """Tests for CollectionFolder.scan()"""

    def test_scan_single_directory_pass(self, fs, folder, monkeypatch):
        """Images and subdirectories are collected in one os.scandir() call"""
        base = folder.folder
        fs.create_file(base.joinpath('a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('boss/hp.png'), contents=FIXTURES['palette.png'])
        calls = []
        original = os.scandir

        def counting_scandir(path):
            calls.append(path)
            return original(path)

        monkeypatch.setattr(os, 'scandir', counting_scandir)
        folder.scan()

        assert calls == [base]
        assert sorted(folder.images) == ['a.png']
        assert list(folder.folders) == ['boss']

    def test_scan_images_and_folders(self, fs, folder, repo):
        """Image files and direct subdirectories are collected, other files are ignored"""
        base = folder.folder
        fs.create_file(base.joinpath('a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('B.PNG'), contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('notes.txt'), contents='notes')
        fs.create_file(base.joinpath('manifest.tsv'), contents='')
        fs.create_file(base.joinpath('boss/hp.png'), contents=FIXTURES['palette.png'])

        with logger.mock_capture_writer() as capture:
            folder.scan()

        assert capture.concat() == ''
        assert sorted(folder.images) == ['B.PNG', 'a.png']
        assert all(isinstance(image, CollectionImage) for image in folder.images.values())
        assert folder.images['a.png'].file == base.joinpath('a.png')
        assert list(folder.folders) == ['boss']
        sub = folder.folders['boss']
        assert isinstance(sub, CollectionFolder)
        assert sub.repo is repo
        assert sub.path == PathStr('collection/combat/boss')
        assert sub.folder == base.joinpath('boss')
        assert sub.manifest_file == base.joinpath('boss/manifest.tsv')
        assert sub.images == {}
        assert sub.folders == {}

    @pytest.mark.parametrize(
        'name, error',
        [
            ('CON.png', 'Filename cannot be reserved system name: CON'),
            ('a?.png', 'Filename should not contain character: "?"'),
            ('bad.', 'Filename cannot end with a <dot>'),
            ('a\tb.png', 'Filename should not contain control character (ASCII: 9)'),
        ],
        ids=['reserved_name', 'invalid_char', 'trailing_dot', 'control_char'],
    )
    def test_scan_invalid_filename(self, fs, folder, name, error):
        """An invalid file name is logged as a warning and ignored"""
        base = folder.folder
        fs.create_file(base.joinpath(name), contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('a.png'), contents=FIXTURES['rgb.png'])

        with logger.mock_capture_writer() as capture:
            folder.scan()

        assert capture.concat() == f"""\
WARNING | Invalid name "{name}" in "{base}": {error}
"""
        assert list(folder.images) == ['a.png']
        assert folder.folders == {}

    @pytest.mark.parametrize(
        'name, error',
        [
            ('a?dir', 'Filename should not contain character: "?"'),
            ('CON', 'Filename cannot be reserved system name: CON'),
        ],
        ids=['invalid_char', 'reserved_name'],
    )
    def test_scan_invalid_dirname(self, fs, folder, name, error):
        """An invalid directory name is logged as a warning and ignored"""
        base = folder.folder
        fs.create_file(base.joinpath(f'{name}/a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('boss/b.png'), contents=FIXTURES['palette.png'])

        with logger.mock_capture_writer() as capture:
            folder.scan()

        assert capture.concat() == f"""\
WARNING | Invalid name "{name}" in "{base}": {error}
"""
        assert folder.images == {}
        assert list(folder.folders) == ['boss']

    def test_scan_replaces_previous_result(self, fs, folder):
        """Scanning again replaces images and folders with the current listing"""
        base = folder.folder
        old_file = base.joinpath('old.png')
        fs.create_file(old_file, contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('old_dir/a.png'), contents=FIXTURES['rgb.png'])
        folder.scan()
        assert sorted(folder.images) == ['old.png']
        assert list(folder.folders) == ['old_dir']

        fs.remove(old_file)
        fs.create_file(base.joinpath('new.png'), contents=FIXTURES['rgb.png'])
        folder.scan()

        assert sorted(folder.images) == ['new.png']
        assert list(folder.folders) == ['old_dir']

    def test_scan_missing_folder(self, repo):
        """Scanning a folder that does not exist leaves empty dicts"""
        folder = CollectionFolder(repo, PathStr('collection/missing'))
        folder.scan()
        assert folder.images == {}
        assert folder.folders == {}

    @pytest.mark.parametrize(
        'kept, ignored, is_dir',
        [
            ('A.png', 'a.png', False),
            ('A.webp', 'a.webp', False),
            ('Map', 'map', True),
        ],
        ids=['image_files', 'webp_files', 'subdirectories'],
    )
    def test_scan_case_collision(self, fs, folder, kept, ignored, is_dir):
        """The first of two names differing only by case is kept, the other is ignored"""
        base = folder.folder
        for name in (kept, ignored):
            if is_dir:
                fs.create_file(base.joinpath(f'{name}/a.png'), contents=FIXTURES['rgb.png'])
            else:
                fs.create_file(base.joinpath(name), contents=FIXTURES['rgb.png'])
        fs.create_file(base.joinpath('other.png'), contents=FIXTURES['rgb.png'])

        with logger.mock_capture_writer() as capture:
            folder.scan()

        assert capture.concat() == f"""\
WARNING | Name "{ignored}" differs only by case from "{kept}" in "{base}", ignored
"""
        if is_dir:
            assert list(folder.folders) == [kept]
            assert list(folder.images) == ['other.png']
        else:
            assert folder.folders == {}
            assert list(folder.images) == [kept, 'other.png']


class TestSync:
    """Tests for CollectionFolder.sync()"""

    def test_sync_adds_local_image(self, fs, repo, folder):
        """A local source image is written as WebP and added to the manifest"""
        # A HEAD commit without manifest covers the missing manifest at HEAD branch
        repo.register_commit('c1', message='init')
        repo.register_head('c1')
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])

        folder.scan()
        folder.sync()

        webp_file = folder.folder.joinpath('a.webp')
        expected = stat_of(webp_file)
        assert expected.file == 'a.webp'
        assert atomic_read_bytes(webp_file)[:4] == b'RIFF'
        assert atomic_read_bytes(webp_file)[8:12] == b'WEBP'
        assert folder.manifest.rows == {'a.webp': expected}
        assert atomic_read_text(folder.manifest_file) == (
            f'{expected.sha1}\t{expected.size}\ta.webp\n'
        )
        assert sorted(os.listdir(folder.folder)) == ['a.png', 'a.webp', 'manifest.tsv']

    @pytest.mark.parametrize(
        'source_name, fixture',
        [
            ('photo.jpg', 'rgb.jpg'),
            ('palette.png', 'palette.png'),
        ],
        ids=['lossy_jpeg', 'palette_png'],
    )
    def test_sync_converts_forced_formats(self, fs, folder, source_name, fixture):
        """Lossy and palette sources are converted because sync writes with force"""
        fs.create_file(folder.folder.joinpath(source_name), contents=FIXTURES[fixture])

        folder.scan()
        folder.sync()

        webp_file = folder.folder.joinpath(PathStr(source_name).with_suffix('.webp').name)
        expected = stat_of(webp_file)
        assert folder.manifest.rows == {expected.file: expected}

    def test_sync_is_idempotent(self, fs, folder):
        """A second scan and sync leaves the manifest unchanged"""
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])
        folder.scan()
        folder.sync()
        content = atomic_read_text(folder.manifest_file)
        rows = dict(folder.manifest.rows)

        folder.scan()
        folder.sync()

        assert folder.manifest.rows == rows
        assert atomic_read_text(folder.manifest_file) == content

    def test_sync_updates_edited_file(self, fs, folder):
        """A local file with a stale manifest row updates sha1 and size"""
        webp_file = folder.folder.joinpath('a.webp')
        fs.create_file(webp_file, contents=FIXTURES['rgb.webp'])
        fs.create_file(folder.manifest_file, contents=f'{SHA1_STALE}\t1\ta.webp\n')

        folder.scan()
        folder.sync()

        expected = stat_of(webp_file)
        assert expected.sha1 != SHA1_STALE
        assert folder.manifest.rows == {'a.webp': expected}
        assert atomic_read_text(folder.manifest_file) == (
            f'{expected.sha1}\t{expected.size}\ta.webp\n'
        )

    def test_sync_keeps_missing_file_in_head(self, fs, repo, folder):
        """A workspace row missing locally is kept when the file is in HEAD"""
        head_content = f'{SHA1_OLD}\t10\told.webp\n'
        register_head_manifest(repo, folder, head_content)
        workspace_content = (
            f'{SHA1_OLD}\t10\told.webp\n'
            f'{SHA1_TEMP}\t20\ttemp.webp\n'
        )
        fs.create_file(folder.manifest_file, contents=workspace_content)

        folder.scan()
        folder.sync()

        assert folder.manifest.rows == {'old.webp': ImageStat(sha1=SHA1_OLD, size=10, file='old.webp')}
        assert atomic_read_text(folder.manifest_file) == head_content

    def test_sync_does_not_resurrect_deleted_head_row(self, fs, repo, folder):
        """A row removed from the workspace manifest is not restored from HEAD"""
        register_head_manifest(repo, folder, f'{SHA1_OLD}\t10\told.webp\n')
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])

        folder.scan()
        folder.sync()

        assert list(folder.manifest.rows) == ['a.webp']
        expected = stat_of(folder.folder.joinpath('a.webp'))
        assert folder.manifest.rows == {'a.webp': expected}
        assert 'old.webp' not in atomic_read_text(folder.manifest_file)

    def test_sync_keeps_head_row_and_adds_local(self, fs, repo, folder):
        """An old HEAD row is kept while a new local file is added"""
        register_head_manifest(repo, folder, f'{SHA1_OLD}\t10\told.webp\n')
        fs.create_file(folder.manifest_file, contents=f'{SHA1_OLD}\t10\told.webp\n')
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])

        folder.scan()
        folder.sync()

        expected = stat_of(folder.folder.joinpath('a.webp'))
        assert folder.manifest.rows == {
            'a.webp': expected,
            'old.webp': ImageStat(sha1=SHA1_OLD, size=10, file='old.webp'),
        }
        assert atomic_read_text(folder.manifest_file) == (
            f'{expected.sha1}\t{expected.size}\ta.webp\n'
            f'{SHA1_OLD}\t10\told.webp\n'
        )

    def test_sync_drops_deleted_new_entry(self, fs, folder):
        """A row not in HEAD is dropped when its local file is gone"""
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])
        folder.scan()
        folder.sync()
        assert list(folder.manifest.rows) == ['a.webp']

        fs.remove(folder.folder.joinpath('a.png'))
        fs.remove(folder.folder.joinpath('a.webp'))
        folder.scan()
        folder.sync()

        assert folder.manifest.rows == {}
        assert atomic_read_text(folder.manifest_file) == ''

    def test_sync_does_not_write_unchanged_manifest(self, fs, folder, monkeypatch):
        """The manifest file is not rewritten when the merged rows are unchanged"""
        fs.create_file(folder.manifest_file, contents=f'{SHA1_OLD}\t10\told.webp\n')
        register_head_manifest(folder.repo, folder, f'{SHA1_OLD}\t10\told.webp\n')

        def fail_write(self):
            raise AssertionError('manifest.tsv must not be written when unchanged')

        monkeypatch.setattr(TsvFile, 'write', fail_write)
        folder.scan()
        folder.sync()

        assert folder.manifest.rows == {'old.webp': ImageStat(sha1=SHA1_OLD, size=10, file='old.webp')}
        assert atomic_read_text(folder.manifest_file) == f'{SHA1_OLD}\t10\told.webp\n'

    def test_sync_does_not_reread_webp(self, fs, folder, monkeypatch):
        """sync takes the webp size and sha1 from write() without reading the file back"""
        source = folder.folder.joinpath('a.png')
        target = folder.folder.joinpath('a.webp')
        fs.create_file(source, contents=FIXTURES['rgb.png'])
        folder.scan()
        calls = []
        original = image_module.atomic_read_bytes

        def counting_read(path):
            calls.append(path)
            return original(path)

        monkeypatch.setattr(image_module, 'atomic_read_bytes', counting_read)
        folder.sync()

        assert calls == [source, target]
        expected = stat_of(target)
        assert folder.manifest.rows == {'a.webp': expected}

    def test_sync_missing_manifest_at_head(self, fs, repo, folder):
        """A HEAD commit without manifest.tsv does not keep a missing local row"""
        repo.register_file('c1', 'collection/combat/notes.txt', b'notes')
        repo.register_commit('c1', message='init')
        repo.register_head('c1')
        fs.create_file(folder.manifest_file, contents=f'{SHA1_TEMP}\t20\ttemp.webp\n')

        folder.scan()
        folder.sync()

        assert folder.manifest.rows == {}
        assert atomic_read_text(folder.manifest_file) == ''

    def test_sync_missing_folder_at_head(self, fs, repo, folder):
        """A HEAD commit without the folder does not keep a missing local row"""
        repo.register_file('c1', 'other.txt', b'other')
        repo.register_commit('c1', message='init')
        repo.register_head('c1')
        fs.create_file(folder.manifest_file, contents=f'{SHA1_TEMP}\t20\ttemp.webp\n')

        folder.scan()
        folder.sync()

        assert folder.manifest.rows == {}
        assert atomic_read_text(folder.manifest_file) == ''

    def test_sync_skips_non_image_files(self, fs, folder):
        """Non-image files in the folder do not enter the manifest"""
        fs.create_file(folder.folder.joinpath('notes.txt'), contents='notes')
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])

        folder.scan()
        folder.sync()

        assert list(folder.manifest.rows) == ['a.webp']

    def test_sync_renames_uppercase_webp_source(self, fs, folder):
        """A `.WEBP` source is renamed to the lowercase name the manifest records"""
        fs.create_file(folder.folder.joinpath('A.WEBP'), contents=FIXTURES['rgb.webp'])

        folder.scan()
        folder.sync()

        webp_file = folder.folder.joinpath('A.webp')
        expected = stat_of(webp_file)
        assert expected.file == 'A.webp'
        assert folder.manifest.rows == {'A.webp': expected}
        assert sorted(os.listdir(folder.folder)) == ['A.webp', 'manifest.tsv']
        assert atomic_read_text(folder.manifest_file) == (
            f'{expected.sha1}\t{expected.size}\tA.webp\n'
        )

    def test_sync_encodes_source_of_existing_webp(self, fs, folder):
        """The WebP file of a source is only encoded when no other source provides it"""
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(folder.folder.joinpath('a.webp'), contents=FIXTURES['rgb.webp'])

        folder.scan()
        with logger.mock_capture_writer() as capture:
            folder.sync()

        assert capture.concat() == ''
        expected = stat_of(folder.folder.joinpath('a.webp'))
        assert folder.manifest.rows == {'a.webp': expected}

    def test_sync_skips_sources_with_the_same_webp_target(self, fs, folder):
        """A `a.png` and a `a.jpg` share the `a.webp` target and are both skipped"""
        fs.create_file(folder.folder.joinpath('a.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(folder.folder.joinpath('a.jpg'), contents=FIXTURES['rgb.jpg'])

        folder.scan()
        with logger.mock_capture_writer() as capture:
            folder.sync()

        assert capture.concat() == f"""\
WARNING | Image "a.png" writes the same WebP "a.webp" as "a.jpg" in "{folder.folder}", all ignored
"""
        assert folder.manifest.rows == {}
        assert sorted(os.listdir(folder.folder)) == ['a.jpg', 'a.png']

    def test_sync_skips_sources_with_case_colliding_targets(self, fs, folder):
        """A `A.png` writes a target that collides with the existing `a.webp`"""
        fs.create_file(folder.folder.joinpath('A.png'), contents=FIXTURES['rgb.png'])
        fs.create_file(folder.folder.joinpath('a.webp'), contents=FIXTURES['rgb.webp'])

        folder.scan()
        with logger.mock_capture_writer() as capture:
            folder.sync()

        assert capture.concat() == f"""\
WARNING | Image "a.webp" writes the same WebP "a.webp" as "A.png" in "{folder.folder}", all ignored
"""
        assert folder.manifest.rows == {}
        assert sorted(os.listdir(folder.folder)) == ['A.png', 'a.webp']
