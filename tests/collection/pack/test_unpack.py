"""
Tests for alasio.collection.pack.unpack.
"""
import os
import zipfile
from hashlib import sha1

import pytest

from alasio.collection.pack.unpack import CollectionUnpack, MatchedMember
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
def unpack(repo, project):
    """
    CollectionUnpack of the mock repository and the mod at its root

    Returns:
        CollectionUnpack: Unpack object under test
    """
    return CollectionUnpack(repo, make_entry(project))


def manifest_text(files):
    """
    Build manifest text of one folder from the image contents

    Args:
        files (dict[str, bytes]): File name -> content

    Returns:
        str: Manifest text
    """
    return ''.join(
        f'{sha1(content).hexdigest()}\t{len(content)}\t{name}\n'
        for name, content in files.items()
    )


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


def write_archive(fs, project, entries, compression=zipfile.ZIP_STORED):
    """
    Create a zip archive holding the given entries

    Args:
        fs: Fake filesystem fixture
        project (PathStr): Repository root
        entries (dict[str, bytes]): Entry name -> content
        compression (int): Compression of the archive. Defaults to ZIP_STORED

    Returns:
        PathStr: Absolute path of the archive
    """
    file = project.joinpath('archive.zip')
    with zipfile.ZipFile(file, mode='w', compression=compression) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return file


def read_local(project, path):
    """
    Read one file unpacked into the repository

    Args:
        project (PathStr): Repository root
        path (str): Repository relative path of the file

    Returns:
        bytes: Content of the file
    """
    return atomic_read_bytes(project.joinpath(path))


def sorted_log_lines(capture):
    """
    Captured log lines sorted, worker threads may log in any order

    Args:
        capture: Mock capture writer context object

    Returns:
        list[str]: Captured log lines sorted
    """
    return sorted(capture.concat().splitlines())


class TestUnpack:
    """Tests for CollectionUnpack.unpack()"""

    def test_extracts_matching_files_from_any_archive_path(self, fs, unpack, repo, project):
        """Declared images are extracted regardless of their path in the archive"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
            'collection/combat/boss/manifest.tsv': manifest_text({'hp.webp': b'webp-hp'}),
        })
        archive = write_archive(fs, project, {
            'anything/random.bin': b'webp-a',
            'other/deep/name': b'webp-hp',
        })

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert read_local(project, 'collection/combat/a.webp') == b'webp-a'
        assert read_local(project, 'collection/combat/boss/hp.webp') == b'webp-hp'
        assert sorted_log_lines(capture) == [
            'INFO | Extracted "anything/random.bin" to "collection/combat/a.webp"',
            'INFO | Extracted "other/deep/name" to "collection/combat/boss/hp.webp"',
        ]

    def test_skips_directory_entries(self, fs, unpack, repo, project):
        """Directory entries of the archive are skipped silently"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {
            'folder/': b'',
            'a.bin': b'webp-a',
        })

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert capture.concat() == 'INFO | Extracted "a.bin" to "collection/combat/a.webp"\n'

    def test_ignores_undeclared_and_mismatched_files(self, fs, unpack, repo, project):
        """Archive files not matching a declared size or content are ignored"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {
            'undeclared_size.bin': b'zz',
            'same_size.bin': b'DIFF__',
            'a.bin': b'webp-a',
        })

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert sorted_log_lines(capture) == [
            'INFO | Extracted "a.bin" to "collection/combat/a.webp"',
            'INFO | Ignored archive file "same_size.bin" (content not declared by the manifest)',
            'INFO | Ignored archive file "undeclared_size.bin" (size not declared by the manifest)',
        ]

    def test_duplicate_content_extracted_once(self, fs, unpack, repo, project):
        """The second archive entry with extracted content is ignored"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {
            'first.bin': b'webp-a',
            'second.bin': b'webp-a',
        })

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert sorted_log_lines(capture) == [
            'INFO | Extracted "first.bin" to "collection/combat/a.webp"',
            'INFO | Ignored archive file "second.bin" (content already extracted)',
        ]

    def test_shared_content_written_to_every_path(self, fs, unpack, repo, project):
        """One archive file fills every manifest path expecting its content"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({
                'a.webp': b'webp-a',
                'copy.webp': b'webp-a',
            }),
        })
        archive = write_archive(fs, project, {'x.bin': b'webp-a'})

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert read_local(project, 'collection/combat/a.webp') == b'webp-a'
        assert read_local(project, 'collection/combat/copy.webp') == b'webp-a'
        assert sorted_log_lines(capture) == [
            'INFO | Extracted "x.bin" to "collection/combat/a.webp"',
            'INFO | Extracted "x.bin" to "collection/combat/copy.webp"',
        ]

    def test_missing_declared_images(self, fs, unpack, repo, project):
        """A declared image missing from the archive fails the unpack"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({
                'a.webp': b'webp-a',
                'b.webp': b'webp-b',
            }),
        })
        archive = write_archive(fs, project, {'a.bin': b'webp-a'})

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is False
        assert read_local(project, 'collection/combat/a.webp') == b'webp-a'
        assert capture.concat() == (
            'INFO | Extracted "a.bin" to "collection/combat/a.webp"\n'
            'WARNING | 1 of 2 collection image(s) declared by the manifest are missing from the archive:\n'
            'WARNING | Missing collection image: "collection/combat/b.webp"\n'
        )

    def test_default_base_is_head(self, fs, unpack, repo, project):
        """The default base reads the manifests of the HEAD commit"""
        repo.register_file('c0', 'collection/combat/manifest.tsv', manifest_text({'old.webp': b'webp-old'}).encode())
        repo.register_commit('c0', message='old')
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'new.webp': b'webp-new'}),
        })
        archive = write_archive(fs, project, {
            'old.bin': b'webp-old',
            'new.bin': b'webp-new',
        })

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert read_local(project, 'collection/combat/new.webp') == b'webp-new'
        assert not project.joinpath('collection/combat/old.webp').exists()
        assert sorted_log_lines(capture) == [
            'INFO | Extracted "new.bin" to "collection/combat/new.webp"',
            'INFO | Ignored archive file "old.bin" (content not declared by the manifest)',
        ]

    def test_base_commit_selects_older_manifest(self, fs, unpack, repo, project):
        """An explicit base commit reads the manifests of that commit"""
        repo.register_file('c0', 'collection/combat/manifest.tsv', manifest_text({'old.webp': b'webp-old'}).encode())
        repo.register_commit('c0', message='old')
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'new.webp': b'webp-new'}),
        })
        archive = write_archive(fs, project, {'old.bin': b'webp-old'})

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive, base='c0')

        assert result is True
        assert read_local(project, 'collection/combat/old.webp') == b'webp-old'
        assert capture.concat() == 'INFO | Extracted "old.bin" to "collection/combat/old.webp"\n'

    def test_empty_base_ignores_everything(self, fs, unpack, repo, project):
        """The empty base declares no image, every archive file is ignored"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {'a.bin': b'webp-a'})

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive, base='empty')

        assert result is True
        assert not project.joinpath('collection/combat/a.webp').exists()
        assert capture.concat() == (
            'INFO | No collection image declared by the manifest, every archive file is ignored\n'
            'INFO | Ignored archive file "a.bin" (size not declared by the manifest)\n'
        )

    def test_read_budget_exhausted(self, fs, unpack, repo, project):
        """A deflated archive expanding past the ratio limit spends the budget"""
        content = b'\0' * 100000
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': content}),
        })
        archive = write_archive(fs, project, {
            'big1.bin': content,
            'big2.bin': content,
        }, compression=zipfile.ZIP_DEFLATED)

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is False
        assert not project.joinpath('collection/combat/a.webp').exists()
        assert capture.concat() == (
            'WARNING | Archive read budget exhausted, remaining archive files are ignored\n'
            'INFO | Ignored archive file "big1.bin" (read budget exhausted)\n'
            'INFO | Ignored archive file "big2.bin" (read budget exhausted)\n'
            'WARNING | 1 of 1 collection image(s) declared by the manifest are missing from the archive:\n'
            'WARNING | Missing collection image: "collection/combat/a.webp"\n'
        )

    def test_missing_archive(self, unpack, project):
        """A missing archive raises FileNotFoundError"""
        with pytest.raises(FileNotFoundError):
            unpack.unpack(project.joinpath('missing.zip'))

    def test_invalid_archive(self, fs, unpack, project):
        """A file that is not a zip archive raises BadZipFile"""
        file = project.joinpath('archive.zip')
        fs.create_file(file, contents=b'not a zip archive')

        with pytest.raises(zipfile.BadZipFile):
            unpack.unpack(file)

    def test_manifest_entries_are_cached(self, unpack, repo):
        """The manifest index of a commit is resolved once and reused"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })

        entries = unpack.manifest_entries('c1')

        assert unpack.manifest_entries('c1') is entries


class TestMatch:
    """Tests for CollectionUnpack.match() and iter_matched()"""

    def test_match_returns_members_without_writing(self, fs, unpack, repo, project):
        """Matched members carry content and paths, the repository is untouched"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
            'collection/combat/boss/manifest.tsv': manifest_text({'hp.webp': b'webp-hp'}),
        })
        archive = write_archive(fs, project, {
            'anything/random.bin': b'webp-a',
            'ignored.bin': b'undeclared',
            'other/deep/name': b'webp-hp',
        })

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive)

        assert all(isinstance(member, MatchedMember) for member in matched)
        assert [(m.name, m.path, m.sha1, m.size, m.data) for m in matched] == [
            (
                'anything/random.bin', 'collection/combat/a.webp',
                sha1(b'webp-a').hexdigest(), len(b'webp-a'), b'webp-a',
            ),
            (
                'other/deep/name', 'collection/combat/boss/hp.webp',
                sha1(b'webp-hp').hexdigest(), len(b'webp-hp'), b'webp-hp',
            ),
        ]
        assert os.listdir(project) == ['archive.zip']
        assert sorted_log_lines(capture) == [
            'INFO | Ignored archive file "ignored.bin" (size not declared by the manifest)',
        ]

    def test_iter_matched_is_the_same_matching(self, fs, unpack, repo, project):
        """iter_matched() yields the same members as match()"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {'a.bin': b'webp-a'})

        with logger.mock_capture_writer():
            matched = unpack.match(archive)
        with logger.mock_capture_writer() as capture:
            iterated = list(unpack.iter_matched(archive))

        assert iterated == matched
        assert capture.concat() == ''

    def test_shared_content_yields_every_manifest_path(self, fs, unpack, repo, project):
        """One archive member fills every manifest path expecting its content"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({
                'a.webp': b'webp-a',
                'copy.webp': b'webp-a',
            }),
        })
        archive = write_archive(fs, project, {'x.bin': b'webp-a'})

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive)

        assert [member.path for member in matched] == [
            'collection/combat/a.webp',
            'collection/combat/copy.webp',
        ]
        assert [member.data for member in matched] == [b'webp-a', b'webp-a']
        assert capture.concat() == ''
        assert os.listdir(project) == ['archive.zip']

    def test_duplicate_content_matched_once(self, fs, unpack, repo, project):
        """The second archive member with matched content is ignored"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {
            'first.bin': b'webp-a',
            'second.bin': b'webp-a',
        })

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive)

        assert [member.name for member in matched] == ['first.bin']
        assert capture.concat() == 'INFO | Ignored archive file "second.bin" (content already extracted)\n'

    def test_missing_declared_images_are_not_reported(self, fs, unpack, repo, project):
        """Matching reports what the archive holds, not what the manifest misses"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({
                'a.webp': b'webp-a',
                'b.webp': b'webp-b',
            }),
        })
        archive = write_archive(fs, project, {'a.bin': b'webp-a'})

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive)

        assert [member.path for member in matched] == ['collection/combat/a.webp']
        assert capture.concat() == ''

    def test_base_commit_selects_manifest(self, fs, unpack, repo, project):
        """An explicit base commit matches against the manifests of that commit"""
        repo.register_file('c0', 'collection/combat/manifest.tsv', manifest_text({'old.webp': b'webp-old'}).encode())
        repo.register_commit('c0', message='old')
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'new.webp': b'webp-new'}),
        })
        archive = write_archive(fs, project, {
            'old.bin': b'webp-old',
            'new.bin': b'webp-new',
        })

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive, base='c0')

        assert [(member.name, member.path) for member in matched] == [
            ('old.bin', 'collection/combat/old.webp'),
        ]
        assert capture.concat() == 'INFO | Ignored archive file "new.bin" (content not declared by the manifest)\n'

    def test_empty_base_ignores_everything(self, fs, unpack, repo, project):
        """The empty base declares no image, every archive file is ignored"""
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': b'webp-a'}),
        })
        archive = write_archive(fs, project, {'a.bin': b'webp-a'})

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive, base='empty')

        assert matched == []
        assert capture.concat() == (
            'INFO | No collection image declared by the manifest, every archive file is ignored\n'
            'INFO | Ignored archive file "a.bin" (size not declared by the manifest)\n'
        )

    def test_read_budget_exhausted(self, fs, unpack, repo, project):
        """A deflated archive expanding past the ratio limit spends the budget"""
        content = b'\0' * 100000
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'a.webp': content}),
        })
        archive = write_archive(fs, project, {
            'big1.bin': content,
            'big2.bin': content,
        }, compression=zipfile.ZIP_DEFLATED)

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive)

        assert matched == []
        assert capture.concat() == (
            'WARNING | Archive read budget exhausted, remaining archive files are ignored\n'
            'INFO | Ignored archive file "big1.bin" (read budget exhausted)\n'
            'INFO | Ignored archive file "big2.bin" (read budget exhausted)\n'
        )

    def test_missing_archive(self, unpack, project):
        """A missing archive raises FileNotFoundError"""
        with pytest.raises(FileNotFoundError):
            unpack.match(project.joinpath('missing.zip'))

    def test_invalid_archive(self, fs, unpack, project):
        """A file that is not a zip archive raises BadZipFile"""
        file = project.joinpath('archive.zip')
        fs.create_file(file, contents=b'not a zip archive')

        with pytest.raises(zipfile.BadZipFile):
            unpack.match(file)


class TestNestedPrefix:
    """The collection tree of a mod that is a subfolder of its repository"""

    def test_only_the_prefixed_tree_is_indexed(self, fs, repo, project):
        """The manifests under the prefix of the mod declare the images"""
        unpack = CollectionUnpack(repo, make_entry(project.joinpath('ExampleMod')))
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'root.webp': b'webp-old'}),
            'ExampleMod/collection/combat/manifest.tsv': manifest_text({'mod.webp': b'webp-mod'}),
        })
        archive = write_archive(fs, project, {'mod.bin': b'webp-mod', 'root.bin': b'webp-old'})

        with logger.mock_capture_writer() as capture:
            result = unpack.unpack(archive)

        assert result is True
        assert read_local(project, 'ExampleMod/collection/combat/mod.webp') == b'webp-mod'
        assert not project.joinpath('collection/combat/root.webp').exists()
        assert sorted_log_lines(capture) == [
            'INFO | Extracted "mod.bin" to "ExampleMod/collection/combat/mod.webp"',
            'INFO | Ignored archive file "root.bin" (content not declared by the manifest)',
        ]

    def test_match_uses_the_prefixed_tree(self, fs, repo, project):
        """Matching only reads the manifests under the prefix of the mod"""
        unpack = CollectionUnpack(repo, make_entry(project.joinpath('ExampleMod')))
        register_commit(repo, 'c1', {
            'collection/combat/manifest.tsv': manifest_text({'root.webp': b'webp-old'}),
            'ExampleMod/collection/combat/manifest.tsv': manifest_text({'mod.webp': b'webp-mod'}),
        })
        archive = write_archive(fs, project, {'mod.bin': b'webp-mod', 'root.bin': b'webp-old'})

        with logger.mock_capture_writer() as capture:
            matched = unpack.match(archive)

        assert [(member.name, member.path) for member in matched] == [
            ('mod.bin', 'ExampleMod/collection/combat/mod.webp'),
        ]
        assert capture.concat() == 'INFO | Ignored archive file "root.bin" (content not declared by the manifest)\n'
