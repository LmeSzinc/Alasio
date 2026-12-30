"""
Folders of the collection image tree.

A CollectionFolder represents one directory in the repository collection tree.
The folder path is kept relative to the repository root so the manifest of the
folder can be read from the git HEAD tree, while the files on disk are
accessed through the absolute path resolved from repo.path.

The manifest of a folder indexes the WebP files next to the source images, see
sync() for how local images, the workspace manifest and the HEAD manifest are
merged.
"""
from alasio.collection.sync.image import EXTENSION_FORMATS, CollectionImage
from alasio.collection.sync.tsvfile import ImageStat, TsvFile
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.calc import get_suffix
from alasio.ext.path.validate import validate_filename
from alasio.logger import logger

# Name of the manifest file in a folder
MANIFEST_NAME = 'manifest.tsv'
# Suffixes of the image files handled by CollectionImage
IMAGE_SUFFIXES = frozenset(EXTENSION_FORMATS)


class CollectionFolder:
    """
    One folder of the collection tree.

    Attributes:
        repo (GitRepo): Repository holding the folder, prepared for reading
        path (PathStr): Folder path relative to the repository root, `/` separated
        root (PathStr): Absolute path of the repository root
        folder (PathStr): Absolute path of the folder
        manifest_file (PathStr): Absolute path of the folder manifest.tsv
        images (dict): CollectionImage of the image files in the folder,
            keyed by file name
        folders (dict): CollectionFolder of the direct subdirectories,
            keyed by directory name
    """

    def __init__(self, repo, path):
        """
        Args:
            repo (GitRepo): Repository holding the folder, prepared with
                read_lazy() or read_full() for reading HEAD files
            path (PathStr): Folder path relative to the repository root,
                `/` separated
        """
        self.repo = repo
        self.path = path
        self.root = PathStr.new(repo.path)
        self.folder = self.root.joinpath(path)
        self.manifest_file = self.folder.joinpath(MANIFEST_NAME)
        self.images = {}
        self.folders = {}

    def __repr__(self):
        return f'{self.__class__.__name__}(path="{self.path}")'

    @cached_property
    def manifest(self):
        """
        The manifest of this folder, loaded once from manifest.tsv.

        Returns:
            TsvFile: Manifest object with the rows read from disk, empty when
                manifest.tsv does not exist
        """
        manifest = TsvFile(self.manifest_file)
        manifest.read()
        return manifest

    def scan(self):
        """
        List the direct files and subdirectories of the folder in one pass.

        The directory is traversed with a single os.scandir() call, so image
        files and subdirectories are classified from the same listing. Every
        file and directory name is checked with validate_filename(), an
        invalid name is logged as a warning and ignored. Image files are
        wrapped into CollectionImage and stored in self.images keyed by file
        name, direct subdirectories are wrapped into CollectionFolder and
        stored in self.folders keyed by directory name. Other files,
        manifest.tsv included, and symbolic links are ignored. Names differing
        only by case collide on a case-insensitive file system: the names are
        visited in sorted order, the first one is kept and every other one is
        logged as a warning and ignored, image files and subdirectories alike.
        Subdirectories are not scanned recursively, call scan() on each child
        folder when needed.
        """
        folder = self.folder
        entries = {}
        for entry in folder.iter_entry():
            name = entry.name
            try:
                validate_filename(name)
            except ValueError as e:
                logger.warning(f'Invalid name "{name}" in "{self.folder}": {e}')
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    entries[name] = True
                    continue
                if entry.is_file(follow_symlinks=False) and get_suffix(name).lower() in IMAGE_SUFFIXES:
                    entries[name] = False
            except FileNotFoundError:
                # The entry disappeared while the directory was being listed
                continue
        images = {}
        folders = {}
        seen = {}
        for name in sorted(entries):
            lower = name.lower()
            first = seen.get(lower)
            if first is not None:
                logger.warning(
                    f'Name "{name}" differs only by case from "{first}" in "{self.folder}", ignored'
                )
                continue
            seen[lower] = name
            if entries[name]:
                folders[name] = CollectionFolder(self.repo, self.path.joinpath(name))
            else:
                images[name] = CollectionImage(folder.joinpath(name))
        self.images = images
        self.folders = folders

    def _head_manifest(self):
        """
        Load the manifest.tsv of this folder from the HEAD commit.

        Returns:
            TsvFile: Manifest object parsed from the HEAD blob, empty when HEAD
                does not exist, the manifest is not in HEAD, or the repository
                root is not a git repository
        """
        manifest = TsvFile(self.manifest_file)
        try:
            head = self.repo.head_get()
        except (FileNotFoundError, NotADirectoryError):
            # A root that is not a git repository has no HEAD commit: a missing
            # .git, or a .git file (worktree/submodule) whose HEAD lookup fails
            # with NotADirectoryError on POSIX, is the same as a missing manifest
            return manifest
        if not head:
            return manifest
        # A folder added after HEAD or never committed has no manifest in HEAD
        entry = self.repo.get_file(head, self.path.joinpath(MANIFEST_NAME))
        if entry is None:
            return manifest
        content = self.repo.cat(entry.sha1).decoded
        manifest.read_text(content.decode('utf-8'))
        return manifest

    def sync(self):
        """
        Sync local images into the manifest of this folder.

        The folder must have been scanned so self.images holds the local image
        files. Every scanned image is loaded and written as a WebP file next to
        the source, and the size and sha1 of the encoded WebP recorded by
        write() form the local index. The local index and the manifest at HEAD
        are merged into the workspace manifest:

        1. A workspace manifest row whose local file exists is replaced by the
           freshly computed row, so a new local file is added and an edited
           local file updates its sha1 and size.
        2. A workspace manifest row whose local file is missing and whose file
           name exists in the HEAD manifest is kept unchanged, treating the
           file as an old image that has not been downloaded yet.
        3. A workspace manifest row whose local file is missing and whose file
           name is not in the HEAD manifest is dropped.
        4. HEAD is only used to decide whether a missing local row is kept, it
           never adds rows, so a row manually deleted from the workspace
           manifest does not come back.
        5. The manifest is written atomically only when the merged rows differ
           from the rows loaded from the workspace manifest.

        Subdirectories are not synced here, call sync() on each folder in
        self.folders when the whole tree is scanned.
        """
        # 1. Load and write every scanned image as WebP. The encoded output
        #    size and sha1 are recorded on the image by write(), so the WebP
        #    files do not have to be read back to build the local index.
        local = {}
        for image in self._sources():
            image.load()
            image.write(force=True)
            image.release()
            name = image.webp_file.name
            local[name] = ImageStat(sha1=image.webp_sha1, size=image.webp_size, file=name)

        # 2. Merge the workspace manifest with the local files and HEAD:
        #    - local file exists: add or update its row with the local stat
        #    - local file missing and the file is in HEAD: keep the row, it is
        #      an old image that has not been downloaded yet
        #    - local file missing and not in HEAD: drop the row
        #    - HEAD never adds rows by itself, so a row manually deleted from
        #      the workspace manifest does not come back
        manifest = self.manifest
        head = self._head_manifest()
        merged = {}
        for file, stat in manifest.rows.items():
            if file in local:
                merged[file] = local[file]
            elif file in head.rows:
                merged[file] = stat

        # 3. Add local files that were not in the workspace manifest
        for file, stat in local.items():
            if file not in merged:
                merged[file] = stat

        # 4. Write the manifest only when the rows changed
        if merged != manifest.rows:
            manifest.rows = merged
            manifest.write()

    def _sources(self):
        """
        List the images to encode into the WebP files of this folder.

        Every image writes the WebP file named after its lowercase target, so
        several images of one folder can share one target: a `a.png` next to a
        `a.jpg` both write `a.webp`, and a `A.png` next to a `a.webp` write
        `A.webp` and `a.webp`, names that collide on a case-insensitive file
        system. A target written twice is logged as a warning and every source
        of it is skipped instead of overwriting each other. The WebP file of a
        source is the target itself and is only encoded when no other source
        provides it.

        Returns:
            list: CollectionImage to encode, in file name order
        """
        sources = {}
        seen = {}
        for _, image in sorted(self.images.items()):
            target = image.webp_file.name
            lower = target.lower()
            first = seen.get(lower)
            if first is None:
                seen[lower] = image
                sources[lower] = image
                continue
            # The WebP file of a source is the target itself, so a source and
            # the WebP file it writes name the same image
            first_is_target = first.source_file.name == first.webp_file.name
            image_is_target = image.source_file.name == target
            if first.webp_file.name == target and first_is_target != image_is_target:
                sources[lower] = first if image_is_target else image
                continue
            logger.warning(
                f'Image "{image.file.name}" writes the same WebP "{target}" as '
                f'"{first.file.name}" in "{self.folder}", all ignored'
            )
            sources[lower] = None
        return [image for image in sources.values() if image is not None]
