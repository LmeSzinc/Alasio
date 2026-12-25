"""
The collection tree of a mod, shared by the classes of the collection package.

The collection folder is a property of the mod: ``Mod.path_collection`` of the
mod entry names the folder relative to the root of the mod. The repository
relative prefix the manifests, the zip entries and the remote mirror are named
by joins it with the path of the mod root inside the repository of the repo:
`collection` when the mod root is the repository root, `ExampleMod/collection`
when the mod is a subfolder of it. Nothing is searched on the disk: the library
is installed as a site-package of the environment of the mod, its own project
root says nothing about the mod, and the entry is the one place the layout of
the mod is stated.

Usage:
    class CollectionSync(CollectionBase):
        ...

    sync = CollectionSync(repo, entry)
    sync.path_collection  # validated folder relative to the mod root
    sync.prefix           # 'collection' or 'ExampleMod/collection'
"""
from alasio.collection.sync.folder import CollectionFolder
from alasio.config.entry.mod_entry import MOD_CONFIG
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.validate import validate_filepath


class CollectionPathError(ValueError):
    """
    Raised when the collection tree of a mod cannot be located, or a path of it
    is not a safe repository relative path.
    """


def validate_path(path):
    """
    Validate a relative path of the layout of a mod, `/` separated.

    The path lands in the repository relative paths of the manifests, of the zip
    entries and of the remote mirror, and in the CI it is derived from the data
    of a PR: it must be a `/` separated relative path of safe components.

    Args:
        path (str): Relative posix path

    Returns:
        str: The path as given

    Raises:
        CollectionPathError: If the path is empty, is not relative, or holds a
            component the path rules of the project refuse
    """
    if not path:
        raise CollectionPathError(f'Path cannot be empty, got "{path}"')
    if '\\' in path:
        raise CollectionPathError(f'Path must be "/" separated, got "{path}"')
    try:
        validate_filepath(path)
    except ValueError as e:
        raise CollectionPathError(f'Invalid relative path "{path}": {e}') from None
    return path


class CollectionBase:
    """
    The collection tree of a mod: the repository, the entry and the tree.

    The entry of the mod states where the collection folder is, the repository
    the caller opened states where the mod is inside it. Both are kept, and the
    derived paths are answered once and cached.

    Attributes:
        repo (GitRepo): Repository holding the mod, prepared with read_lazy() or
            read_full() for reading commit files
        entry (ModEntry): Entry of the mod, created at its root in the working tree
        path_collection (str): Collection folder declared by the entry, relative
            to the mod root, validated once
        folder (PathStr): Absolute path of the collection folder
        repo_root (PathStr): Absolute path of the repository root
        prefix (str): Repository relative posix path of the collection tree,
            `collection` or `ExampleMod/collection`
        collection (CollectionFolder): Root folder of the collection tree
    """

    def __init__(self, repo, entry):
        """
        Args:
            repo (GitRepo): Repository holding the mod, prepared with read_lazy()
                or read_full() for reading commit files
            entry (ModEntry): Entry of the mod, created at its root in the
                working tree of the repository

        Raises:
            CollectionPathError: If the entry carries no location, or is the
                entry of the library
        """
        if not entry.root:
            raise CollectionPathError(
                'The entry carries no location, the collection tree of a mod '
                'needs the working tree: use an entry created at the root of the mod')
        if entry.path_config != MOD_CONFIG:
            raise CollectionPathError(
                f'The library is not a mod, it has no collection tree '
                f'(path_config="{entry.path_config}")')
        self.repo = repo
        self.entry = entry

    @cached_property
    def path_collection(self):
        """
        The collection folder the entry declares, relative to the mod root.

        Returns:
            str: Relative path from the mod root to the collection folder

        Raises:
            CollectionPathError: If the declaration is not a safe relative path
        """
        return validate_path(self.entry.path_collection)

    @cached_property
    def folder(self):
        """
        Returns:
            PathStr: Absolute path of the collection folder
        """
        return PathStr.new(self.entry.root).joinpath(self.path_collection)

    @cached_property
    def repo_root(self):
        """
        Returns:
            PathStr: Absolute path of the repository root
        """
        return PathStr.new(self.repo.path)

    @cached_property
    def prefix(self):
        """
        Returns:
            str: Repository relative posix path of the collection tree

        Raises:
            CollectionPathError: If the mod root is not inside the repository
        """
        sub = PathStr.new(self.entry.root).subpath_to(self.repo_root.abspath())
        if sub is None:
            raise CollectionPathError(
                f'The mod root "{self.entry.root}" is not inside the repository "{self.repo.path}"')
        return f'{sub}/{self.path_collection}' if sub else self.path_collection

    @cached_property
    def collection(self):
        """
        Returns:
            CollectionFolder: Root folder of the collection tree
        """
        return CollectionFolder(self.repo, PathStr(self.prefix))
