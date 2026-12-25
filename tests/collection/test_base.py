"""
Tests for alasio.collection.base.

The collection folder is a property of the mod, declared by its entry
(`path_collection` relative to the mod root); the repository relative prefix
joins it with the location of the mod root inside the repository of the repo.
"""
import pytest

from alasio.collection.base import CollectionBase, CollectionPathError, validate_path
from alasio.collection.sync.folder import CollectionFolder
from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401


def make_repo(root):
    """
    Build a repository stub rooted at a folder

    Args:
        root (str): Absolute root folder of the repository

    Returns:
        object: Repository answering `path` only
    """
    return type('Repo', (), {'path': str(root)})()


def make_entry(root, path_collection=None):
    """
    Build the entry of a mod at a root of the fake filesystem

    Args:
        root (str): Absolute root folder of the mod
        path_collection (str, optional): Declared collection folder. Defaults
            to None, the default of the model

    Returns:
        ModEntry: Entry with a declaration of the name only
    """
    fields = {'name': 'test'}
    if path_collection is not None:
        fields['path_collection'] = path_collection
    return ModEntry(root, data=ModEntryModel.build(**fields))


class TestValidatePath:
    """The relative path of the layout of a mod."""

    @pytest.mark.parametrize('path', [
        'collection',
        'ExampleMod/collection',
        'a/b/c',
        'shots-2/collection',
    ])
    def test_valid(self, path):
        """A relative path of safe components is kept as it is."""
        assert validate_path(path) == path

    @pytest.mark.parametrize('path, reason', [
        ('', 'cannot be empty'),
        (None, 'cannot be empty'),
        # a separator of another system is not a path of the repository
        ('ExampleMod\\collection', 'must be "/" separated'),
        # a rooted path: the path names a folder of the repository tree
        ('/collection', 'Invalid relative path'),
        ('C:/collection', 'Invalid relative path'),
        # a traversal or a doubled separator
        ('a/../collection', 'Invalid relative path'),
        ('a/./collection', 'Invalid relative path'),
        ('collection/', 'Invalid relative path'),
        # a reserved name of a system
        ('CON', 'Invalid relative path'),
        ('a/con.txt/x', 'Invalid relative path'),
    ])
    def test_invalid(self, path, reason):
        """A path that leaves the tree or is not safe is refused."""
        with pytest.raises(CollectionPathError, match=reason):
            validate_path(path)


class TestCollectionBase:
    """The collection tree of a mod, shared by the classes of the package."""

    def test_path_collection(self):
        """The declared folder is read off the entry and kept as it is."""
        tree = CollectionBase(make_repo('/repo'), make_entry('/repo'))

        assert tree.path_collection == 'collection'
        assert tree.path_collection is tree.path_collection

        custom = CollectionBase(make_repo('/repo'), make_entry('/repo', 'shots'))
        assert custom.path_collection == 'shots'

    def test_folder(self):
        """The folder on the disk is the mod root joined with the folder."""
        tree = CollectionBase(make_repo('/repo'), make_entry('/repo'))
        assert tree.folder == PathStr('/repo/collection')

        nested = CollectionBase(make_repo('/repo'), make_entry('/repo/ExampleMod', 'shots'))
        assert nested.folder == PathStr('/repo/ExampleMod/shots')

    def test_prefix(self):
        """The prefix joins the mod root in the repository with the folder."""
        root = CollectionBase(make_repo('/repo'), make_entry('/repo'))
        assert root.prefix == 'collection'

        nested = CollectionBase(make_repo('/repo'), make_entry('/repo/ExampleMod'))
        assert nested.prefix == 'ExampleMod/collection'

        custom = CollectionBase(make_repo('/repo'), make_entry('/repo/a/b', 'assets/shots'))
        assert custom.prefix == 'a/b/assets/shots'

    def test_collection(self):
        """The root folder of the tree is addressed by the prefix."""
        repo = make_repo('/repo')
        tree = CollectionBase(repo, make_entry('/repo/ExampleMod'))

        assert isinstance(tree.collection, CollectionFolder)
        assert tree.collection.path == PathStr('ExampleMod/collection')
        assert tree.collection.folder == PathStr('/repo/ExampleMod/collection')

    def test_repo_root(self):
        """The repository root is the path of the repository of the caller."""
        tree = CollectionBase(make_repo('/repo'), make_entry('/repo'))

        assert tree.repo_root == PathStr('/repo')

    def test_entry_without_location(self):
        """An entry parsed from a source has no tree to answer."""
        entry = ModEntry.from_source('Mod:\n  name: m\n')

        with pytest.raises(CollectionPathError, match='carries no location'):
            CollectionBase(make_repo('/repo'), entry)

    def test_library_entry(self):
        """The library is not a mod, it has no collection tree."""
        with pytest.raises(CollectionPathError, match='The library is not a mod'):
            CollectionBase(make_repo('/repo'), ModEntry.alasio)

    @pytest.mark.parametrize('declared', [
        # a traversal out of the mod root
        '../collection',
        # a rooted path
        '/collection',
        # a separator of another system
        'assets\\shots',
        # a name a system refuses
        'CON',
    ])
    def test_unsafe_declared_folder(self, declared):
        """A declared folder that is not a safe relative path is refused."""
        tree = CollectionBase(make_repo('/repo'), make_entry('/repo', declared))

        with pytest.raises(CollectionPathError):
            _ = tree.path_collection

    def test_mod_outside_the_repository(self):
        """A mod root outside the repository has no prefix in it."""
        tree = CollectionBase(make_repo('/repo'), make_entry('/other/mod'))

        with pytest.raises(CollectionPathError, match='is not inside the repository'):
            _ = tree.prefix
