"""
Helpers of the tests of ConfigMigrator.

The tests run on the shipped ExampleMod: its settings, its models, its task
index and its version files are the ones the mod ships, so a test states the
user data of an old config in the keys the mod really has and reads back what a
chain made of it.

A test that needs a chain of its own declares the index and the sources of the
version files in memory, see ``use_chain()`` and ``use_alasio_chain()``: the
settings and the models are still the ones of the mod, only its history differs.
"""
import re
import types
from types import SimpleNamespace

import msgspec
import pytest

from alasio.config.entry.model import MigrateFileRef, MigrateFuncRef
from alasio.config.migrate.runner import ConfigMigrator
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.ext import env
from alasio.logger import logger

# The config of a test is the memory database, one per process
MEMORY = ':memory:'
# The name the shipped mod of the repository declares
MOD_NAME = 'example_mod'
# The mod of the repository, whose settings every test migrates
EXAMPLE_MOD = env.ALASIO_ROOT.joinpath('ExampleMod')

# The callback python answers for a keyword the function does not take
TYPE_ERROR = "migrate_one() got an unexpected keyword argument 'Main_Fleet'"
# The message msgspec answers for a value that is not msgpack at all
DECODE_ERROR = 'DecodeError: MessagePack data is malformed: trailing characters (byte 1)'


def migrate_source(name, args, body=()):
    """
    Source of a migration function over the rows it declares.

    Args:
        name (str): Function name
        args (dict): key: argument name, value: (task, group) of the row
        body (list[str]): Body lines, written at the indentation of a function

    Returns:
        str: Python source
    """
    signature = ', '.join(f'{arg}: dict' for arg in args)
    if not body:
        return f'def {name}({signature}) -> None:\n    pass\n'
    lines = ''.join(f'    {line}\n' for line in body)
    return f'def {name}({signature}) -> None:\n{lines}'


def step(name, args, *body):
    """
    Source and index entry of one migration function, the value of a version.

    Args:
        name (str): Function name
        args (dict): key: argument name, value: (task, group) of the row
        body (str): Body lines of the function

    Returns:
        tuple: (source, [(name, args)])
    """
    return migrate_source(name, args, body), [(name, args)]


def migrate_ref(file, funcs):
    """
    One entry of migrate.index.json.

    Args:
        file (str): Path of the version file, relative to the config folder
        funcs (list): key: function name, value: {argument: (task, group)}

    Returns:
        MigrateFileRef:
    """
    return MigrateFileRef(
        file=file,
        func=[MigrateFuncRef(name=name, args=args) for name, args in funcs])


def chain_target(index):
    """
    Highest version an index reaches, for the target a test declares.

    Args:
        index (dict): key: version as the file holds it

    Returns:
        int: The highest version a key names, 0 without a valid key
    """
    versions = []
    for key in index:
        try:
            version = int(key)
        except (TypeError, ValueError):
            continue
        if version >= 1:
            versions.append(version)
    return max(versions, default=0)


def use_index(monkeypatch, mod, index):
    """
    Declare migrate.index.json of the mod and the version it reaches.

    The target version of the chain is generated into the declaration of the
    mod, so a test that states its own chain states the target next to it.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain is declared
        index (dict): key: version as the file holds it, value: MigrateFileRef
    """
    monkeypatch.setattr(mod, 'migrate_index_data', lambda: index)
    monkeypatch.setattr(mod, 'config_version', chain_target(index))


def forbid_index(monkeypatch, mod):
    """
    Fail the test when the executor reads the chain of the mod.

    The target version is declared in the mod, so a config that needs no version
    must never touch migrate.index.json: a read of it is a bug, not a slow path.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain must stay unread
    """
    monkeypatch.setattr(
        mod, 'migrate_index_data',
        lambda: pytest.fail('migrate.index.json must not be read'))


def make_loader(sources, events, context=None):
    """
    A loader of version files from source strings.

    Args:
        sources (dict): key: file name, value: python source, None for a file
            that cannot be loaded
        events (list): Receives the name of every file that is loaded
        context (dict): Names every file can read

    Returns:
        callable: file -> module
    """
    def load(file):
        name = re.search(r'[^/\\]+$', file).group()
        events.append(name)
        source = sources[name]
        if source is None:
            raise ImportError(f'file "{name}" cannot be loaded')
        module = types.ModuleType(name.partition('.')[0])
        module.__dict__.update(context or {})
        exec(compile(source, name, 'exec'), module.__dict__)
        return module

    return load


def use_files(monkeypatch, mod, sources, context=None):
    """
    Serve the version files of a chain from source strings.

    The executor loads every version file before the lock, through the loader
    of the mod. A test that states its own chain serves the files from memory,
    so nothing of the mod is written.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain is declared
        sources (dict): key: file name the index names, value: python source,
            None for a file that cannot be loaded
        context (dict): Names every file can read, e.g. an event list its
            functions append to

    Returns:
        list[str]: Receives the name of every file the executor loads, in order
    """
    events = []
    monkeypatch.setattr(mod, 'get_migrate_module', make_loader(sources, events, context))
    return events


def use_chain(monkeypatch, mod, versions, context=None):
    """
    Declare a chain of versions of the mod and serve their files from source.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain is declared
        versions (dict): key: version, value: (source, [(function, args)])
            source (str | None): python source of the version file
            args (dict): key: argument name, value: (task, group)
        context (dict): Names the version files can read

    Returns:
        list[str]: The files the executor loads, in order
    """
    index = {}
    sources = {}
    for version, (source, funcs) in versions.items():
        file = f'_migrate/v{version}.py'
        sources[f'v{version}.py'] = source
        index[str(version)] = migrate_ref(file, funcs)
    use_index(monkeypatch, mod, index)
    return use_files(monkeypatch, mod, sources, context)


def use_alasio_chain(monkeypatch, mod, versions, context=None):
    """
    Declare the chain of alasio and the version the mod declares for it.

    The alasio chain of the installation under test is read through a stand-in:
    the interface is the one the executor reads, ``migrate_index_data()`` and
    ``get_migrate_module()``.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose declared alasio version is set
        versions (dict): key: version, value: (source, [(function, args)])
        context (dict): Names the version files can read

    Returns:
        SimpleNamespace: The alasio the executor reads
    """
    index = {}
    sources = {}
    for version, (source, funcs) in versions.items():
        file = f'_migrate/v{version}.py'
        sources[f'v{version}.py'] = source
        index[str(version)] = migrate_ref(file, funcs)
    monkeypatch.setattr(mod, 'alasio_config_version', chain_target(index))
    return SimpleNamespace(
        name='alasio',
        migrate_index_data=lambda: index,
        get_migrate_module=make_loader(sources, [], context),
    )


def use_no_alasio_chain(monkeypatch, mod):
    """
    Declare that the installation ships no chain of alasio.

    The tests of the chain of a mod on its own state the data a config holds when
    the library has nothing to convert: the chain of alasio of the installed
    release is not part of the run, whatever that release ships.
    ``test_runner_alasio.py`` states both chains instead.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose declared alasio version is cleared
    """
    monkeypatch.setattr(mod, 'alasio_config_version', 0)
    # The executor reads the chain through a cached property of its class, so
    # the stand-in is installed there and every migrator of the test sees it
    monkeypatch.setattr(ConfigMigrator, 'alasio_migrate_index_data', {})


def write_row(task, group, value):
    """
    Write a config row, a dict or raw bytes.

    Args:
        task (str): Owner task of the row
        group (str): Group name of the row
        value (dict | bytes): The setting of the row

    Returns:
        bytes: The stored payload
    """
    if isinstance(value, (bytes, bytearray)):
        data = bytes(value)
    else:
        data = msgspec.msgpack.encode(value)
    AlasioConfigTable(MEMORY).upsert_row(
        [ConfigRow(task=task, group=group, value=data)],
        conflicts=('task', 'group'), updates='value')
    return data


def read_row(task, group):
    """
    Read a config row.

    Args:
        task (str): Owner task of the row
        group (str): Group name of the row

    Returns:
        ConfigRow | None:
    """
    return AlasioConfigTable(MEMORY).select_one(task=task, group=group)


def row_value(task, group):
    """
    Read the setting of a config row.

    Args:
        task (str): Owner task of the row
        group (str): Group name of the row

    Returns:
        dict | None: None without a row
    """
    row = read_row(task, group)
    if row is None:
        return None
    return msgspec.msgpack.decode(row.value)


def write_version(version, mod=MOD_NAME, alasio_version=0):
    """
    Write the version record of the config.
    """
    AlasioKeyTable(MEMORY).config_version_set(
        ConfigVersion(mod=mod, version=version, alasio_version=alasio_version))


def read_version():
    """
    Read the version record of the config.

    Returns:
        ConfigVersion | None:
    """
    return AlasioKeyTable(MEMORY).config_version_get()


def write_mod(name=MOD_NAME):
    """
    Record the mod of the config, the key a config carries from its creation.
    """
    AlasioKeyTable(MEMORY).mod_set(name)


def migrate(mod, alasio=None):
    """
    Run the chains of the mod over the config of the memory database.

    Args:
        mod (Mod): The mod that owns the config
        alasio: The chain of alasio to use instead of the installed one, None
            for the alasio of the installation

    Returns:
        ConfigMigrationResult:
    """
    migrator = ConfigMigrator(mod, MEMORY)
    if alasio is not None:
        # the executor caches the alasio it reads the chain from
        migrator.__dict__['alasio'] = alasio
    return migrator.ensure()


def migrate_logged(mod, expected, alasio=None):
    """
    Run the migration capturing and asserting its complete log.

    Args:
        mod (Mod): The mod that owns the config
        expected (str): The complete expected log
        alasio: The chain of alasio to use instead of the installed one

    Returns:
        ConfigMigrationResult:
    """
    with logger.mock_capture_writer() as capture:
        result = migrate(mod, alasio)
    assert capture.concat() == expected
    return result
