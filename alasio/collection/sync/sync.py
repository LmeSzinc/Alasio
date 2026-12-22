"""
Synchronize the collection image tree of a repository.
"""
from alasio.collection.sync.folder import CollectionFolder
from alasio.ext.cache import cached_property
from alasio.ext.concurrent.threadpool import ThreadPool
from alasio.ext.path import PathStr
from alasio.git.repo import GitRepo

# Folder of the collection tree relative to the repository root
COLLECTION_PATH = PathStr('collection')
# Threads of a sync run. Every folder job mixes CPU-bound work (image decoding
# and WebP encoding) with IO-bound work (file reads and atomic writes), so a
# couple of threads overlap the CPU work of one folder with the IO of another.
# More threads add GIL contention on the Python parts of the job (parsing
# headers, building rows) without more overlap to gain, so four is enough.
WORKERS = 4
# Dedicated pool of collection sync runs: the shared THREAD_POOL serves the
# blocking calls of the whole process (device IO, http, cmd), a sync run must
# not queue behind them nor fill the shared pool with its image jobs.
SYNC_POOL = ThreadPool(pool_size=WORKERS)


class CollectionSync:
    """
    Synchronize the collection folders of a repository.

    Attributes:
        root (str): Absolute path of the repository root
    """

    def __init__(self, root):
        """
        Args:
            root (str): Absolute path of the repository root
        """
        self.root = root

    @cached_property
    def repo(self):
        """
        Repository of the root, prepared for reading the files of HEAD.

        The repository is opened lazily, scan() does not need it; the first
        access reads the git objects with read_lazy().

        Returns:
            GitRepo: Repository read with read_lazy()
        """
        return GitRepo(self.root).read_lazy()

    @cached_property
    def collection(self):
        """
        Root folder of the collection tree, the `collection/` directory.

        Returns:
            CollectionFolder: Folder whose relative path is `collection`
        """
        return CollectionFolder(self.repo, COLLECTION_PATH)

    def _iter_folders(self):
        """
        Iterate every folder of the scanned collection tree, root included.

        The children of a folder are taken from its scanned `folders` dict,
        so scan() has to be called first to see the whole tree. The tree is
        walked depth-first, the root comes first.

        Yields:
            CollectionFolder: Folders of the collection tree
        """
        stack = [self.collection]
        while stack:
            folder = stack.pop()
            yield folder
            stack.extend(folder.folders.values())

    def scan(self):
        """
        Scan the whole collection tree recursively.

        The collection root and every subdirectory below it are scanned with
        CollectionFolder.scan(), filling the images and folders of every
        folder of the tree.
        """
        for folder in self._iter_folders():
            folder.scan()

    def sync(self):
        """
        Sync every folder of the scanned collection tree.

        The tree must have been scanned with scan() first. Every folder writes
        its local images as WebP files and merges them into its manifest.tsv
        against the manifest at HEAD, see CollectionFolder.sync(). Folders are
        independent (each one has its own files and manifest), so they are
        synced concurrently on SYNC_POOL. All folders are waited for before an
        error is raised, so no folder keeps writing after the call returns.

        Raises:
            CollectionImageError: If an image of a folder can not be loaded,
                written or converted
            FileNotFoundError: If a source image disappears while syncing
            OSError: If a file can not be read or written
        """
        jobs = [SYNC_POOL.start_thread_soon(folder.sync) for folder in self._iter_folders()]
        first_error = None
        for job in jobs:
            try:
                job.get()
            except Exception as e:
                if first_error is None:
                    first_error = e
        if first_error is not None:
            raise first_error
