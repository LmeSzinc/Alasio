"""
Pack the collection images added between two commits into a zip archive.

The manifests of the collection tree (`collection/**/manifest.tsv`) index the
images of the folder they live in, the images themselves stay out of the git
history. Comparing two commits therefore tells which images the working tree
holds but no delivery has carried yet: every manifest row that is new or whose
size/sha1 changed is resolved against the local files and packed into an
archive that keeps the repository directory structure.
"""
from alasio.collection.pack.writer import ZipWriter
from alasio.collection.sync.folder import MANIFEST_NAME
from alasio.collection.sync.sync import SYNC_POOL
from alasio.collection.sync.tsvfile import TsvFile
from alasio.ext.path import PathStr
from alasio.logger import logger

# Root folder of the collection tree relative to the repository root
COLLECTION_PATH = 'collection'
# Separator of the repository relative paths
SEP = '/'


class CollectionPack:
    """
    Pack the collection images added between two commits.

    Attributes:
        repo (GitRepo): Repository holding the collection tree, prepared with
            read_lazy() or read_full() for reading commit files
        root (PathStr): Absolute path of the repository root
    """

    def __init__(self, repo):
        """
        Args:
            repo (GitRepo): Repository holding the collection tree, prepared
                with read_lazy() or read_full() for reading commit files
        """
        self.repo = repo
        self.root = PathStr.new(repo.path)

    def __repr__(self):
        return f'{self.__class__.__name__}(root="{self.root}")'

    @staticmethod
    def _is_manifest(path):
        """
        Check whether a repository path is a manifest of the collection tree.

        Args:
            path (str): File path relative to the repository root

        Returns:
            bool: True for `collection/**/manifest.tsv`
        """
        folder, _, name = path.rpartition(SEP)
        if name != MANIFEST_NAME:
            return False
        return folder == COLLECTION_PATH or folder.startswith(f'{COLLECTION_PATH}{SEP}')

    def _target_commit(self, target):
        """
        Resolve the target commit, HEAD when omitted.

        Args:
            target (str | None): Commit sha1, None for HEAD

        Returns:
            str: Commit sha1, empty when the repository has no HEAD yet
        """
        if target is None:
            return self.repo.head_get()
        return target

    def _blob_text(self, sha1):
        """
        Read the text of one blob of the repository.

        Args:
            sha1 (str): Blob sha1

        Returns:
            str: UTF-8 decoded content of the blob
        """
        return self.repo.cat(sha1).decoded.decode('utf-8')

    def _manifest_blobs(self, base, target):
        """
        List the manifests whose content differs between two commits.

        A base given as None or an empty string is the empty tree: every
        manifest of the target is listed against an empty base manifest.

        Args:
            base (str | None): Base commit sha1, None for the empty tree
            target (str): Target commit sha1

        Returns:
            dict[str, tuple[str, str]]: Manifest path relative to the
                repository root mapped to the (base, target) blob sha1 of the
                manifest, the base sha1 is empty when the manifest is new
        """
        if not base:
            files = self.repo.list_files(target)
            return {
                path: ('', entry.sha1)
                for path, entry in files.items()
                if self._is_manifest(path)
            }

        added, modified, _ = self.repo.compare_commit(base, target)
        manifests = {
            path: ('', entry.sha1)
            for path, entry in added.items()
            if self._is_manifest(path)
        }
        for path, entry in modified.items():
            if not self._is_manifest(path):
                continue
            base_entry = self.repo.get_file(base, path)
            manifests[path] = (base_entry.sha1 if base_entry else '', entry.sha1)
        return manifests

    def diff(self, base=None, target=None):
        """
        List the images added or modified between two commits.

        Every manifest that differs between the commits is parsed at both
        commits, the rows that are new or whose size/sha1 changed are resolved
        to the repository relative path of the image, e.g.
        `collection/combat/boss/hp.webp`. A removed row is not a new image.

        Args:
            base (str | None): Base commit sha1, None for the empty tree.
                Defaults to None.
            target (str | None): Target commit sha1, None for HEAD.
                Defaults to None.

        Returns:
            list[str]: Repository relative paths of the images, sorted by path
        """
        target = self._target_commit(target)
        if not target:
            return []
        images = set()
        for path, (base_sha1, target_sha1) in self._manifest_blobs(base, target).items():
            folder, _, _ = path.rpartition(SEP)
            new = TsvFile(path)
            new.read_text(self._blob_text(target_sha1))
            old = TsvFile(path)
            if base_sha1:
                old.read_text(self._blob_text(base_sha1))
            for name, stat in new.rows.items():
                previous = old.rows.get(name)
                if previous is not None and previous.sha1 == stat.sha1 and previous.size == stat.size:
                    continue
                images.add(f'{folder}{SEP}{name}')
        return sorted(images)

    def pack(self, output, base=None, target=None, force=False):
        """
        Pack the images added between two commits into a zip archive.

        The archive keeps the layout of the repository: every entry is the
        repository relative path of the image, e.g.
        `collection/combat/boss/hp.webp`.

        A recorded image missing from the local files is logged as a warning
        with every missing path listed. Without force the pack fails and no
        archive is written; with force the present images are packed anyway.
        No new image is a successful pack with nothing to write, an empty
        archive is never written. The local files are scanned by the calling
        thread and added to the archive concurrently on the collection sync
        thread pool.

        Args:
            output (str): Path of the zip archive to write
            base (str | None): Base commit sha1, None for the empty tree.
                Defaults to None.
            target (str | None): Target commit sha1, None for HEAD.
                Defaults to None.
            force (bool): True to pack the present images when some recorded
                images are missing. Defaults to False.

        Returns:
            bool: True when the pack succeeded (the images are packed, or
                there is no new image), False when the pack failed (images
                are missing without force, or no image is present to pack)
        """
        images = self.diff(base=base, target=target)
        if not images:
            logger.info('No new collection image between the commits, nothing to pack')
            return True

        files = {}
        missing = []
        for image in images:
            file = self.root.joinpath(image)
            if file.isfile():
                files[image] = file
            else:
                missing.append(image)

        if missing:
            logger.warning(
                f'{len(missing)} of {len(images)} collection image(s) are missing locally:'
            )
            for image in missing:
                logger.warning(f'Missing collection image: "{image}"')

        if not files:
            logger.warning('No packable collection image, nothing to pack')
            return False
        if missing and not force:
            return False

        output = PathStr.new(output)
        with ZipWriter(output) as writer:
            jobs = [
                SYNC_POOL.start_thread_soon(writer.add_file, file, image)
                for image, file in files.items()
            ]
            # Wait for every job, so no thread keeps writing after a failure
            first_error = None
            for job in jobs:
                try:
                    job.get()
                except Exception as e:
                    if first_error is None:
                        first_error = e
            if first_error is not None:
                raise first_error
        logger.info(f'Packed {len(files)} collection image(s) into "{output}"')
        return True
