"""
Unpack the collection images of a zip archive into the local repository.

The archive may come from an untrusted source and its entries may sit at any
path under any name: only the content matters. The manifests of the base
commit declare the images the repository expects, every archive member whose
size and sha1 match a declared row is written to the repository path of that
row, every other member is ignored. The written paths come from the manifests,
never from the archive, so archive entries need no path validation.

`match()` and `iter_matched()` expose the same content matching without
writing anything: the caller receives the content of the matching members and
the repository paths of the manifest rows expecting it, e.g. to verify the
images of a pull request before packing the verified members into an upload
archive.
"""
from hashlib import sha1

import msgspec

from alasio.collection.base import CollectionBase
from alasio.collection.pack.pack import HEAD, is_manifest, resolve_commit
from alasio.collection.pack.reader import ZipReader
from alasio.collection.sync.sync import SYNC_POOL
from alasio.collection.sync.tsvfile import TsvFile
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_write
from alasio.logger import logger

# A zip bomb expands far past the size of its archive: the total number of
# bytes read from an archive is limited to this multiple of its file size.
# Images neither stored nor deflated compress by a few percent at most, so a
# legitimate archive stays far below this ratio even with ignored members.
MAX_COMPRESSION_RATIO = 20


class MatchedMember(msgspec.Struct):
    """
    The content of one archive member matched to one repository path.

    Attributes:
        name (str): Name of the archive member holding the content
        path (str): Repository relative path of the manifest row expecting
            the content
        sha1 (str): Lowercase hexadecimal SHA-1 of the content
        size (int): Size of the content in bytes
        data (bytes): Content of the archive member
    """
    name: str
    path: str
    sha1: str
    size: int
    data: bytes


def _write_image(file, data, name, path):
    """
    Write one extracted image to the repository and log the extraction.

    Args:
        file (PathStr): Absolute path of the image to write
        data (bytes): Content of the image
        name (str): Name of the archive member holding the content
        path (str): Repository relative path of the image
    """
    atomic_write(file, data)
    logger.info(f'Extracted "{name}" to "{path}"')


class CollectionUnpack(CollectionBase):
    """
    Unpack the collection images of a zip archive into the repository.

    The collection tree is the one of CollectionBase: the folder the entry
    declares, in the repository the manifests and the images are read of.
    """

    def __repr__(self):
        return f'{self.__class__.__name__}(root="{self.repo_root}")'

    @cached_property
    def _manifests(self):
        """
        Manifest index cache, keyed by the resolved commit sha1.

        Returns:
            dict[str, dict[tuple[str, int], list[str]]]: Manifest index of
                every commit that has been resolved so far
        """
        return {}

    def manifest_entries(self, commit):
        """
        Index the images declared by the manifests of one commit.

        The index of a commit is cached on the instance, so later matches and
        unpacks of the same commit do not parse the manifests again.

        Args:
            commit (str): Commit sha1, empty for the empty tree

        Returns:
            dict[tuple[str, int], list[str]]: Mapping of the (sha1, size) of
                every declared row to the repository relative paths that
                expect the image
        """
        cache = self._manifests
        try:
            return cache[commit]
        except KeyError:
            pass
        expected = {}
        if commit:
            manifests = sorted(
                (path, entry)
                for path, entry in self.repo.list_files(commit).items()
                if is_manifest(path, self.prefix)
            )
            for path, entry in manifests:
                manifest = TsvFile(path)
                manifest.read_text(self.repo.cat(entry.sha1).decoded.decode('utf-8'))
                folder, _, _ = path.rpartition('/')
                for name, stat in manifest.rows.items():
                    key = (stat.sha1, stat.size)
                    paths = expected.get(key)
                    if paths is None:
                        expected[key] = [f'{folder}/{name}']
                    else:
                        paths.append(f'{folder}/{name}')
        cache[commit] = expected
        return expected

    def _iter_matched(self, file, expected):
        """
        Read the archive and match its member contents against a manifest index.

        An archive member whose content matches a declared row yields one
        MatchedMember per repository path of the row, whatever path or name
        the member holds inside the archive. Matched content is yielded once,
        a later member with the same content is ignored. The archive is read
        with a budget proportional to its file size, so a zip bomb can not
        expand past the ratio limit.

        Args:
            file (str): Path of the zip archive to read
            expected (dict[tuple[str, int], list[str]]): Manifest index of
                the commit, the (sha1, size) of every declared row mapped to
                the repository relative paths that expect the image

        Yields:
            MatchedMember: Content of one archive member and the repository
                path of the row expecting it, in archive order

        Raises:
            FileNotFoundError: If the archive does not exist
            zipfile.BadZipFile: If the file is not a zip archive
        """
        budget = PathStr.new(file).stat().st_size * MAX_COMPRESSION_RATIO
        sizes = {size for _, size in expected}
        matched = set()
        exhausted = False
        with ZipReader(file, budget=budget) as reader:
            if not expected:
                logger.info('No collection image declared by the manifest, every archive file is ignored')
            for member in reader.iter_files():
                name = member.name
                if member.encrypted:
                    logger.info(f'Ignored archive file "{name}" (encrypted)')
                    continue
                size = member.size
                if size not in sizes:
                    logger.info(f'Ignored archive file "{name}" (size not declared by the manifest)')
                    continue
                if reader.exhausted:
                    if not exhausted:
                        exhausted = True
                        logger.warning('Archive read budget exhausted, remaining archive files are ignored')
                    logger.info(f'Ignored archive file "{name}" (read budget exhausted)')
                    continue
                data = member.read()
                if data is None:
                    if reader.exhausted:
                        if not exhausted:
                            exhausted = True
                            logger.warning('Archive read budget exhausted, remaining archive files are ignored')
                        logger.info(f'Ignored archive file "{name}" (read budget exhausted)')
                    else:
                        logger.info(f'Ignored archive file "{name}" (unreadable or larger than its declared size)')
                    continue
                digest = sha1(data).hexdigest()
                key = (digest, len(data))
                paths = expected.get(key)
                if paths is None:
                    logger.info(f'Ignored archive file "{name}" (content not declared by the manifest)')
                    continue
                if key in matched:
                    logger.info(f'Ignored archive file "{name}" (content already extracted)')
                    continue
                matched.add(key)
                for path in paths:
                    yield MatchedMember(name=name, path=path, sha1=digest, size=len(data), data=data)

    def iter_matched(self, file, base=HEAD):
        """
        Iterate the repository paths filled by the content of a zip archive.

        Same content matching as match(), yielding the matched members one by
        one while the archive is read: nothing is written to the repository,
        the caller receives the content of every matching member with the
        repository path of the manifest row expecting it. Matched content is
        yielded once, a later member with the same content is ignored; archive
        members matching no declared row are ignored and logged. The declared
        rows the archive does not hold are not reported, the caller decides
        what a missing image means.

        Args:
            file (str): Path of the zip archive to match
            base (str): Base commit alias or sha1, `head` for the HEAD commit.
                Defaults to 'head'.

        Yields:
            MatchedMember: Content of one archive member and the repository
                path of the manifest row expecting it, in archive order

        Raises:
            FileNotFoundError: If the archive does not exist
            zipfile.BadZipFile: If the file is not a zip archive
        """
        commit = resolve_commit(self.repo, base)
        yield from self._iter_matched(file, self.manifest_entries(commit))

    def match(self, file, base=HEAD):
        """
        Match the content of a zip archive against the manifests, writing nothing.

        Every manifest row declared at the base commit expects one image of
        its size and sha1: every archive member whose content matches a row is
        returned for each repository path of the row, whatever path or name
        the member holds inside the archive. The archive is read with a budget
        proportional to its file size, so a zip bomb can not expand past the
        ratio limit. Archive members matching no row are ignored and logged;
        the declared rows the archive does not hold are not reported, the
        caller decides what a missing image means.

        Args:
            file (str): Path of the zip archive to match
            base (str): Base commit alias or sha1, `head` for the HEAD commit.
                Defaults to 'head'.

        Returns:
            list[MatchedMember]: Content of the matching archive members with
                the repository paths expecting them, in archive order

        Raises:
            FileNotFoundError: If the archive does not exist
            zipfile.BadZipFile: If the file is not a zip archive
        """
        return list(self.iter_matched(file, base=base))

    def unpack(self, file, base=HEAD):
        """
        Extract the collection images of a zip archive into the repository.

        Every manifest row declared at the base commit expects one image of
        its size and sha1: an archive member whose content matches a row is
        written to the repository path of the row, whatever path or name the
        member holds inside the archive. An archive member matching no row is
        ignored and logged. The archive is read with a budget proportional to
        its file size, so a zip bomb can not expand past the ratio limit. The
        content matching is the one of match(); the matched images are written
        on the collection sync thread pool while the calling thread keeps
        reading the archive, each worker logs the extracted image once its
        write completes.

        Args:
            file (str): Path of the zip archive to unpack
            base (str): Base commit alias or sha1, `head` for the HEAD commit.
                Defaults to 'head'.

        Returns:
            bool: True when every image the base manifests declare was
                extracted from the archive, False when some are missing

        Raises:
            FileNotFoundError: If the archive does not exist
            zipfile.BadZipFile: If the file is not a zip archive
        """
        commit = resolve_commit(self.repo, base)
        expected = self.manifest_entries(commit)
        extracted = set()
        jobs = []
        for matched in self._iter_matched(file, expected):
            extracted.add((matched.sha1, matched.size))
            job = SYNC_POOL.start_thread_soon(
                _write_image, self.repo_root.joinpath(matched.path), matched.data, matched.name, matched.path)
            jobs.append(job)

        # Wait for every write, so no thread keeps writing after a failure
        first_error = None
        for job in jobs:
            try:
                job.get()
            except Exception as e:
                if first_error is None:
                    first_error = e
        if first_error is not None:
            raise first_error

        total = sum(len(paths) for paths in expected.values())
        missing = sorted(
            path
            for key, paths in expected.items()
            if key not in extracted
            for path in paths
        )
        if missing:
            logger.warning(
                f'{len(missing)} of {total} collection image(s) declared by the manifest are missing from the archive:'
            )
            for path in missing:
                logger.warning(f'Missing collection image: "{path}"')
            return False
        return True
