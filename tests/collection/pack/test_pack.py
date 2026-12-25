"""
Tests for alasio.collection.pack.pack.
"""
import os
import zipfile

import pytest

from alasio.collection.pack.pack import CollectionPack
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

SHA1_A = 'a' * 40
SHA1_B = 'b' * 40
# MockGitRepo normalizes line endings with the builtin list of the project
GITATTRIBUTES = atomic_read_bytes(env.ALASIO_ROOT.joinpath('.gitattributes'))


@pytest.fixture
def project(fs):
    """
    Repository root on the fake filesystem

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

    Args:
        fs: Fake filesystem fixture
        project (PathStr): Repository root

    Returns:
        MockGitRepo: Repository whose path is the project root
    """
    fs.create_file(env.ALASIO_ROOT.joinpath('.gitattributes'), contents=GITATTRIBUTES)
    return MockGitRepo(str(project))


def make_entry(root):
    """
    Entry of a mod at a root of the fake filesystem

    Args:
        root (str): Absolute root folder of the mod

    Returns:
        ModEntry: Entry whose declaration is the default one
    """
    return ModEntry(str(root), data=ModEntryModel.build(name='test'))


@pytest.fixture
def pack(repo, project):
    """
    CollectionPack of the mock repository and the mod at its root

    Returns:
        CollectionPack: Pack object under test
    """
    return CollectionPack(repo, make_entry(project))


def manifest_text(rows):
    """
    Build the text of a manifest

    Args:
        rows (list[tuple[str, int, str]]): (sha1, size, file) rows

    Returns:
        str: Manifest text
    """
    return ''.join(f'{sha1}\t{size}\t{file}\n' for sha1, size, file in rows)


def register_commit(repo, sha1, manifests):
    """
    Register one commit carrying the given manifests as the HEAD commit

    Args:
        repo (MockGitRepo): Repository to register into
        sha1 (str): Commit sha1
        manifests (dict[str, str]): Manifest repo path -> manifest text
    """
    for path, content in manifests.items():
        repo.register_file(sha1, path, content.encode('utf-8'))
    repo.register_commit(sha1, message='test')
    repo.register_head(sha1)


def make_image(fs, project, path, content):
    """
    Create one local image file

    Args:
        fs: Fake filesystem fixture
        project (PathStr): Repository root
        path (str): Repository relative path of the image
        content (bytes): File content
    """
    fs.create_file(project.joinpath(path), contents=content)


def read_archive(output):
    """
    Read the entries of an archive

    Args:
        output (PathStr): Path of the archive

    Returns:
        dict[str, bytes]: Entry name mapped to its content
    """
    with zipfile.ZipFile(output) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


class TestDiff:
    """Tests for CollectionPack.diff()"""

    def test_empty_base_lists_all_head_images(self, pack, repo):
        """The default base is the empty tree, every HEAD image is new"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_B, 20, 'b.webp'),
            ]),
            'collection/combat/boss/manifest.tsv': manifest_text([(SHA1_A, 10, 'hp.webp')]),
        })

        assert pack.diff() == [
            'collection/combat/a.webp',
            'collection/combat/b.webp',
            'collection/combat/boss/hp.webp',
        ]

    def test_images_directly_under_collection(self, pack, repo):
        """A manifest at the collection root indexes images of that root"""
        register_commit(repo, 'c1', {
            'collection/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })

        assert pack.diff() == ['collection/a.webp']

    def test_added_rows_between_commits(self, pack, repo):
        """Only the rows added after the base commit are new"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        register_commit(repo, 'c2', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_B, 20, 'b.webp'),
            ]),
        })

        assert pack.diff(base='c1', target='c2') == ['collection/combat/b.webp']

    def test_modified_row_is_new(self, pack, repo):
        """A row whose sha1 or size changed is new"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_A, 10, 'size.webp'),
                (SHA1_A, 10, 'hash.webp'),
            ]),
        })
        register_commit(repo, 'c2', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_A, 11, 'size.webp'),
                (SHA1_B, 10, 'hash.webp'),
            ]),
        })

        assert pack.diff(base='c1', target='c2') == [
            'collection/combat/hash.webp',
            'collection/combat/size.webp',
        ]

    def test_removed_row_is_not_new(self, pack, repo):
        """A row deleted after the base commit is not a new image"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_B, 20, 'b.webp'),
            ]),
        })
        register_commit(repo, 'c2', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })

        assert pack.diff(base='c1', target='c2') == []

    def test_new_manifest_folder(self, pack, repo):
        """A manifest added after the base commit lists every row"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        register_commit(repo, 'c2', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
            'collection/combat/boss/manifest.tsv': manifest_text([(SHA1_B, 20, 'hp.webp')]),
        })

        assert pack.diff(base='c1', target='c2') == ['collection/combat/boss/hp.webp']

    def test_same_commit_has_no_new_image(self, pack, repo):
        """Comparing a commit with itself gives no new image"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })

        assert pack.diff(base='c1', target='c1') == []

    def test_manifests_outside_collection_are_ignored(self, pack, repo):
        """Only manifests of the collection tree are indexed"""
        register_commit(repo, 'c1', {
            'other/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
            'manifest.tsv': manifest_text([(SHA1_A, 10, 'b.webp')]),
            'collection/combat/notes.txt': 'not a manifest',
        })

        assert pack.diff() == []

    def test_repository_without_head(self, pack):
        """A repository without HEAD has no new image"""
        assert pack.diff() == []

    def test_empty_target_lists_nothing(self, pack, repo):
        """An empty target commit lists nothing"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })

        assert pack.diff(base='c1', target='empty') == []

    def test_default_aliases(self, pack, repo):
        """The default inputs are the empty and head aliases"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })

        assert pack.diff() == pack.diff(base='empty', target='head')


class TestPack:
    """Tests for CollectionPack.pack()"""

    def test_pack_all_new_images(self, fs, pack, repo, project):
        """New images are packed with the repository directory layout"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
            'collection/combat/boss/manifest.tsv': manifest_text([(SHA1_B, 20, 'hp.webp')]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        make_image(fs, project, 'collection/combat/boss/hp.webp', b'webp-hp')
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output)

        assert result is True
        assert read_archive(output) == {
            'collection/combat/a.webp': b'webp-a',
            'collection/combat/boss/hp.webp': b'webp-hp',
        }
        with zipfile.ZipFile(output) as archive:
            assert all(
                info.compress_type == zipfile.ZIP_STORED
                for info in archive.infolist()
            )
        assert capture.concat() == f'INFO | Packed 2 collection image(s) into "{output}"\n'

    def test_pack_only_images_of_the_range(self, fs, pack, repo, project):
        """Only the images added between base and target are packed"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        register_commit(repo, 'c2', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_B, 20, 'b.webp'),
            ]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        make_image(fs, project, 'collection/combat/b.webp', b'webp-b')
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output, base='c1', target='c2')

        assert result is True
        assert read_archive(output) == {'collection/combat/b.webp': b'webp-b'}
        assert capture.concat() == f'INFO | Packed 1 collection image(s) into "{output}"\n'

    def test_pack_no_new_image(self, fs, pack, repo, project):
        """No new image is a successful pack that writes no archive"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output, base='c1', target='c1')

        assert result is True
        assert not output.exists()
        assert capture.concat() == 'INFO | No new collection image between the commits, nothing to pack\n'

    def test_pack_missing_image_without_force(self, fs, pack, repo, project):
        """A missing image fails the pack and every missing path is listed"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_B, 20, 'missing_b.webp'),
            ]),
            'collection/combat/boss/manifest.tsv': manifest_text([(SHA1_B, 20, 'hp.webp')]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output)

        assert result is False
        assert not output.exists()
        assert capture.concat() == (
            'WARNING | 2 of 3 collection image(s) are missing locally:\n'
            'WARNING | Missing collection image: "collection/combat/boss/hp.webp"\n'
            'WARNING | Missing collection image: "collection/combat/missing_b.webp"\n'
        )

    def test_pack_missing_image_with_force(self, fs, pack, repo, project):
        """force packs the present images and succeeds"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([
                (SHA1_A, 10, 'a.webp'),
                (SHA1_B, 20, 'missing_b.webp'),
            ]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output, force=True)

        assert result is True
        assert read_archive(output) == {'collection/combat/a.webp': b'webp-a'}
        assert capture.concat() == (
            'WARNING | 1 of 2 collection image(s) are missing locally:\n'
            'WARNING | Missing collection image: "collection/combat/missing_b.webp"\n'
            f'INFO | Packed 1 collection image(s) into "{output}"\n'
        )

    def test_pack_all_images_missing(self, fs, pack, repo, project):
        """No present image fails the pack and writes no archive even with force"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output, force=True)

        assert result is False
        assert not output.exists()
        assert capture.concat() == (
            'WARNING | 1 of 1 collection image(s) are missing locally:\n'
            'WARNING | Missing collection image: "collection/combat/a.webp"\n'
            'WARNING | No packable collection image, nothing to pack\n'
        )

    def test_pack_creates_output_folder(self, fs, pack, repo, project):
        """The output folder and its parents are created"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        output = project.joinpath('out/nested/assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output)

        assert result is True
        assert read_archive(output) == {'collection/combat/a.webp': b'webp-a'}
        assert capture.concat() == f'INFO | Packed 1 collection image(s) into "{output}"\n'

    def test_pack_replaces_previous_archive(self, fs, pack, repo, project):
        """A successful pack replaces an existing archive and leaves no tmp file"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        make_image(fs, project, 'collection/combat/a.webp', b'webp-a')
        output = project.joinpath('assets.zip')
        fs.create_file(output, contents=b'old')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output)

        assert result is True
        assert read_archive(output) == {'collection/combat/a.webp': b'webp-a'}
        assert sorted(os.listdir(project)) == ['assets.zip', 'collection']
        assert capture.concat() == f'INFO | Packed 1 collection image(s) into "{output}"\n'


class TestNestedPrefix:
    """The collection tree of a mod that is a subfolder of its repository"""

    def test_diff_reads_only_the_prefixed_manifests(self, repo, project):
        """The manifests of the mod are the ones under its prefix"""
        pack = CollectionPack(repo, make_entry(project.joinpath('ExampleMod')))
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'root.webp')]),
            'ExampleMod/collection/combat/manifest.tsv': manifest_text([(SHA1_B, 20, 'mod.webp')]),
        })

        assert pack.diff() == ['ExampleMod/collection/combat/mod.webp']

    def test_pack_keeps_the_prefixed_paths(self, fs, repo, project):
        """The archive entries carry the repository relative path of the mod"""
        pack = CollectionPack(repo, make_entry(project.joinpath('ExampleMod')))
        register_commit(repo, 'c1', {
            'ExampleMod/collection/combat/manifest.tsv': manifest_text([(SHA1_A, 10, 'a.webp')]),
        })
        make_image(fs, project, 'ExampleMod/collection/combat/a.webp', b'webp-a')
        output = project.joinpath('assets.zip')

        with logger.mock_capture_writer() as capture:
            result = pack.pack(output)

        assert result is True
        assert read_archive(output) == {'ExampleMod/collection/combat/a.webp': b'webp-a'}
        assert capture.concat() == f'INFO | Packed 1 collection image(s) into "{output}"\n'
