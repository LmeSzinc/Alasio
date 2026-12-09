"""
Tests of ConfigMigrator, the executor of the config update chain of a mod.

The mod under test is the shipped ExampleMod: its settings are the data the
tests migrate, so a test states the user data of an old config in the keys the
mod really has (``Main_Emotion``, ``OpsiGeneral_OpsiGeneral``, ...) and reads
back what the chain of the mod made of it. The models, the task index and the
update files of the mod are the ones it ships, nothing of the mod is restated
here.

A test that needs a chain of its own declares the index and the sources of the
version files in memory, see ``use_chain()``: the settings and the models are
still the ones of the mod, only its history differs.
"""
import re
import types

import msgspec
import pytest

from alasio.config.entry.mod import Mod
from alasio.config.entry.mod_entry import ModEntry
from alasio.config.entry.model import UpdateFileRef, UpdateFuncRef
from alasio.config.table.config import AlasioConfigTable, ConfigRow
from alasio.config.table.key import AlasioKeyTable, ConfigVersion
from alasio.config.update.runner import ConfigMigrator
from alasio.db.table import AlasioTable
from alasio.ext import env
from alasio.logger import logger

# The config of a test is the memory database, one per process
MEMORY = ':memory:'
# The name the shipped mod of the repository declares
MOD_NAME = 'example_mod'
# The mod of the repository, whose settings every test migrates
EXAMPLE_MOD = env.ALASIO_ROOT.joinpath('ExampleMod')


# The callback python answers for a keyword the function does not take
TYPE_ERROR = "update_one() got an unexpected keyword argument 'Main_Fleet'"
# The message msgspec answers for a value that is not msgpack at all
DECODE_ERROR = 'DecodeError: MessagePack data is malformed: trailing characters (byte 1)'


def update_source(name, args, body=()):
    """
    Source of an update function over the rows it declares.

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
    Source and index entry of one update function, the value of a version.

    Args:
        name (str): Function name
        args (dict): key: argument name, value: (task, group) of the row
        body (str): Body lines of the function

    Returns:
        tuple: (source, [(name, args)])
    """
    return update_source(name, args, body), [(name, args)]


def update_ref(file, funcs):
    """
    One entry of update.index.json.

    Args:
        file (str): Path of the version file, relative to the config folder
        funcs (list): key: function name, value: {argument: (task, group)}

    Returns:
        UpdateFileRef:
    """
    return UpdateFileRef(
        file=file,
        func=[UpdateFuncRef(name=name, args=args) for name, args in funcs])


def use_index(monkeypatch, mod, index):
    """
    Declare update.index.json of the mod and the version it reaches.

    The target version of the chain is generated into the declaration of the
    mod, so a test that states its own chain states the target next to it.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain is declared
        index (dict): key: version as the file holds it, value: UpdateFileRef
    """
    monkeypatch.setattr(mod, 'update_index_data', lambda: index)
    monkeypatch.setattr(mod, 'config_version', chain_target(index))


def forbid_index(monkeypatch, mod):
    """
    Fail the test when the executor reads the chain of the mod.

    The target version is declared in the mod, so a config that needs no version
    must never touch update.index.json: a read of it is a bug, not a slow path.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain must stay unread
    """
    monkeypatch.setattr(
        mod, 'update_index_data',
        lambda: pytest.fail('update.index.json must not be read'))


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

    monkeypatch.setattr(mod, 'get_update_module', load)
    return events


def use_chain(monkeypatch, mod, updates, context=None):
    """
    Declare a chain of versions and serve their files from source.

    Args:
        monkeypatch (MonkeyPatch): The test fixture
        mod (Mod): The mod whose chain is declared
        updates (dict): key: version, value: (source, [(function, args)])
            source (str | None): python source of the version file
            args (dict): key: argument name, value: (task, group)
        context (dict): Names the version files can read

    Returns:
        list[str]: The files the executor loads, in order
    """
    index = {}
    sources = {}
    for version, (source, funcs) in updates.items():
        file = f'_update/v{version}.py'
        sources[f'v{version}.py'] = source
        index[str(version)] = update_ref(file, funcs)
    use_index(monkeypatch, mod, index)
    return use_files(monkeypatch, mod, sources, context)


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


def migrate(mod):
    """
    Run the chain of the mod over the config of the memory database.

    Args:
        mod (Mod): The mod that owns the config

    Returns:
        ConfigMigrationResult:
    """
    return ConfigMigrator(mod, MEMORY).ensure()


@pytest.fixture
def mod(monkeypatch):
    """
    The shipped ExampleMod.

    The models load the way the backend loads them: every file is executed on
    its own, the classes of the test process stay untouched.
    """
    monkeypatch.setattr(env, 'PROCESS_ROLE', 'backend')
    return Mod(ModEntry(EXAMPLE_MOD))


class TestShippedChain:
    """
    The chain the mod ships, run over the settings of an old config.
    """

    def test_an_old_config_is_brought_to_the_target_version(self, mod):
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 0})
        write_row('Main', 'StopCondition', {'RunCount': -1})
        write_row('Main', 'Submarine', {'DistanceToBoss': 1})
        write_row('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_main_emotion: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" v2 update_opsi_general: set OpsiGeneral.OpsiGeneral.OilLimit=500
INFO | [ConfigMigration] ":memory:" v2 update_main_stop_condition: set Main.StopCondition.RunCount=0
INFO | [ConfigMigration] ":memory:" v3 update_main_submarine: set Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" v3 update_main_enemy_priority: del Main.EnemyPriority.EnemyScaleBalanceWeight
INFO | [ConfigMigration] ":memory:" 0 -> 3
"""
        assert result.status == 'migrated'
        assert result.from_version == 0
        assert result.to_version == 3
        assert result.versions == (1, 2, 3)
        assert result.rows_written == 5
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('OpsiGeneral', 'OpsiGeneral') == {'OilLimit': 500}
        # RunCount is back at the default of the model, so the row holds no
        # setting at all and is stored as the empty map
        assert read_row('Main', 'StopCondition').value == b'\x80'
        assert row_value('Main', 'Submarine') == {'DistanceToBoss': '1_grid_to_boss'}
        assert read_row('Main', 'EnemyPriority').value == b'\x80'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_a_config_at_the_target_version_loads_no_file_and_logs_nothing(self, mod):
        write_version(3)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.from_version == 3
        assert result.to_version == 3
        assert result.versions == ()
        assert result.rows_written == 0

    def test_a_config_without_a_chain_is_up_to_date(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.to_version == 0
        assert read_version() is None

    def test_only_the_versions_after_the_record_run(self, mod):
        write_mod()
        write_version(1)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 0})
        write_row('Main', 'StopCondition', {'RunCount': -1})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v2 update_opsi_general: set OpsiGeneral.OpsiGeneral.OilLimit=500
INFO | [ConfigMigration] ":memory:" v2 update_main_stop_condition: set Main.StopCondition.RunCount=0
INFO | [ConfigMigration] ":memory:" 1 -> 3
"""
        assert result.from_version == 1
        assert result.to_version == 3
        assert result.versions == (2, 3)
        assert row_value('OpsiGeneral', 'OpsiGeneral') == {'OilLimit': 500}
        assert row_value('Main', 'StopCondition') == {}
        # v1 did not run, so its setting is the one the user wrote
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_version_without_functions_still_advances(self, monkeypatch, mod):
        use_chain(monkeypatch, mod, {
            1: ('value = 1\n', []),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.versions == (1,)
        assert read_version().version == 1


class TestNoUpdate:
    """
    A config that needs no version only compares two numbers.

    The target version is generated into the declaration of the mod, so a config
    that is already there (or past it, or not ours) is answered from the key
    table alone: update.index.json is not read, no version file is loaded and no
    lock is taken. The chain is read only when there is something to run.
    """

    def test_an_up_to_date_config_reads_no_index_and_takes_no_lock(self, monkeypatch, mod):
        write_version(3)
        forbid_index(monkeypatch, mod)
        monkeypatch.setattr(
            AlasioTable, 'exclusive_transaction',
            lambda self: pytest.fail('a config at the target version needs no lock'))

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.from_version == 3
        assert result.to_version == 3

    def test_a_config_ahead_of_the_chain_reads_no_index(self, monkeypatch, mod):
        write_version(4)
        forbid_index(monkeypatch, mod)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        reason = 'it is at version 4, ahead of the chain of "example_mod" at version 3'
        assert capture.concat() == f"""\
WARNING | [ConfigMigration] ":memory:" is left as it is: {reason}
"""
        assert result.reason == reason
        assert result.status == 'skipped'

    def test_a_config_of_another_mod_reads_no_index(self, monkeypatch, mod):
        write_mod('other_mod')
        forbid_index(monkeypatch, mod)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: it belongs to mod "other_mod"
"""
        assert result.status == 'skipped'

    def test_the_target_comes_from_the_declaration_not_from_the_index(self, monkeypatch, mod):
        """The version in the declaration decides, even with no index on disk"""
        write_version(3)
        forbid_index(monkeypatch, mod)

        assert migrate(mod).to_version == 3

    def test_a_config_that_needs_a_run_reads_the_index(self, monkeypatch, mod):
        """The counterpart: a run does read the chain it is about to execute"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        reads = []
        original = type(mod).update_index_data

        def spy(self):
            reads.append(self.name)
            return original(self)

        monkeypatch.setattr(type(mod), 'update_index_data', spy)
        migrate(mod)

        assert reads == [MOD_NAME]


class TestChainIndex:
    """
    The chain is update.index.json, and only what it lists runs.
    """

    def test_a_version_missing_from_the_index_is_skipped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'StopCondition', {'RunCount': 5})
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            3: step('update_oil', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition['OilLimit'] = 2000"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config update v2 of "example_mod" is not in the index, skipped
INFO | [ConfigMigration] ":memory:" v1 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" v3 update_oil: add Main.StopCondition.OilLimit=2000
INFO | [ConfigMigration] ":memory:" 0 -> 3
"""
        assert result.versions == (1, 3)
        assert result.to_version == 3
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('Main', 'StopCondition') == {'OilLimit': 2000, 'RunCount': 5}

    def test_a_version_file_that_cannot_load_is_skipped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (None, []),
            2: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config update v1 ("_update/v1.py") cannot load: ImportError: file "v1.py" cannot be loaded
INFO | [ConfigMigration] ":memory:" v2 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 2
"""
        assert result.versions == (2,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert read_version().version == 2

    def test_nothing_runnable_leaves_the_config_at_its_version(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (None, []),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config update v1 ("_update/v1.py") cannot load: ImportError: file "v1.py" cannot be loaded
WARNING | [ConfigMigration] ":memory:" is left at version 0: no update file could run
"""
        assert result.status == 'skipped'
        assert result.reason == 'no update file could run'
        assert result.to_version == 0
        assert read_version() is None
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_missing_file_stops_the_stamp_at_the_last_version_that_ran(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
            2: (None, []),
            3: (None, []),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config update v2 ("_update/v2.py") cannot load: ImportError: file "v2.py" cannot be loaded
WARNING | Config update v3 ("_update/v3.py") cannot load: ImportError: file "v3.py" cannot be loaded
INFO | [ConfigMigration] ":memory:" v1 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.versions == (1,)
        assert result.to_version == 1
        assert read_version().version == 1
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    @pytest.mark.parametrize('key', ['0', '-1', 'one', 'v1'])
    def test_an_invalid_version_does_not_start_a_chain(self, monkeypatch, mod, key):
        """A key that is not a version is no version: nothing runs, nothing logs"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {
            key: update_ref('_update/v1.py', [('update_mode', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert result.to_version == 0
        assert read_version() is None
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_valid_version_survives_an_invalid_one(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {
            'one': update_ref('_update/v1.py', []),
            '1': update_ref('_update/v1.py', [('update_mode', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        use_files(monkeypatch, mod, {'v1.py': update_source(
            'update_mode', {'Main_Emotion': ('Main', 'Emotion')},
            ["Main_Emotion['Mode'] = 'calculate_ignore'"])})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config update index of "example_mod": invalid version "one", skipped
INFO | [ConfigMigration] ":memory:" v1 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.versions == (1,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_duplicate_version_keeps_the_first_entry(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {
            '1': update_ref('_update/v1.py', [('update_mode', {'Main_Emotion': ('Main', 'Emotion')})]),
            '01': update_ref('_update/dup.py', [('update_dup', {'Main_Emotion': ('Main', 'Emotion')})]),
        })
        use_files(monkeypatch, mod, {
            'v1.py': update_source('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                                   ["Main_Emotion['Mode'] = 'calculate_ignore'"]),
            'dup.py': update_source('update_dup', {'Main_Emotion': ('Main', 'Emotion')},
                                    ["Main_Emotion['Mode'] = 'calculate'"]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config update index of "example_mod": duplicate version 1, skipped
INFO | [ConfigMigration] ":memory:" v1 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.versions == (1,)
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_config_ahead_of_the_chain_is_left_alone(self, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_version(4)

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        reason = 'it is at version 4, ahead of the chain of "example_mod" at version 3'
        assert capture.concat() == f"""\
WARNING | [ConfigMigration] ":memory:" is left as it is: {reason}
"""
        assert result.status == 'skipped'
        assert result.reason == reason
        assert result.from_version == 4
        assert result.to_version == 4
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=4, alasio_version=0)
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}


class TestInPlace:
    """
    A function mutates the row it receives, and the rows survive each other.
    """

    def test_a_version_sets_one_arg_and_keeps_the_others(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Fleet': 2, 'Mode': 'hunt_only'})
        use_chain(monkeypatch, mod, {
            1: step('update_distance', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['DistanceToBoss'] = '1_grid_to_boss'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_distance: add Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert row_value('Main', 'Submarine') == {
            'Fleet': 2,
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        }
        assert result.rows_written == 1

    def test_a_tuple_arg_takes_a_new_value(self, monkeypatch, mod):
        write_mod()
        write_row('OpsiGeneral', 'OpsiGeneral', {'AkashiShopFilter': ('ActionPoint100',)})
        use_chain(monkeypatch, mod, {
            1: step('update_filter', {'OpsiGeneral_OpsiGeneral': ('OpsiGeneral', 'OpsiGeneral')},
                    "OpsiGeneral_OpsiGeneral['AkashiShopFilter'] = ('ActionPoint100', 'RepairPack')"),
        })

        migrate(mod)

        assert row_value('OpsiGeneral', 'OpsiGeneral') == {
            'AkashiShopFilter': ['ActionPoint100', 'RepairPack'],
        }

    def test_pop_removes_one_arg(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'StopCondition', {'OilLimit': 2000, 'RunCount': 5})
        use_chain(monkeypatch, mod, {
            1: step('update_pop', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition.pop('RunCount', None)"),
        })

        migrate(mod)

        assert row_value('Main', 'StopCondition') == {'OilLimit': 2000}

    def test_a_value_set_to_the_default_is_omitted(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_default', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate'"),
        })

        result = migrate(mod)

        # the model writes a field at its default by leaving it out, so a
        # setting the update reset to the default is stored as the empty map
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert result.rows_written == 1

    def test_only_the_non_default_fields_of_a_row_are_written(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {
            'Fleet': 2,
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        })
        use_chain(monkeypatch, mod, {
            1: step('update_back', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'do_not_use'",
                    "Main_Submarine['DistanceToBoss'] = '2_grid_to_boss'"),
        })

        migrate(mod)

        # Fleet = 2 is the only field that differs from the default, and it is
        # the only field the stored row holds
        assert read_row('Main', 'Submarine').value == msgspec.msgpack.encode({'Fleet': 2})

    def test_clear_writes_the_empty_map(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})
        use_chain(monkeypatch, mod, {
            1: step('update_clear', {'Main_EnemyPriority': ('Main', 'EnemyPriority')},
                    'Main_EnemyPriority.clear()'),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_clear: del Main.EnemyPriority.EnemyScaleBalanceWeight
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        # the row is not deleted: the empty map is what every reader treats as
        # every arg at its default
        assert read_row('Main', 'EnemyPriority').value == b'\x80'
        assert result.rows_written == 1

    def test_a_row_without_content_is_not_created(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_nothing', {'Main_HpControl': ('Main', 'HpControl')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        # a row that never existed and stays empty is the row a reader already
        # falls back to
        assert read_row('Main', 'HpControl') is None
        assert result.rows_written == 0

    def test_an_untouched_empty_map_is_not_written(self, monkeypatch, mod):
        write_mod()
        raw = write_row('Main', 'Emotion', b'\x80')
        before = read_row('Main', 'Emotion')
        use_chain(monkeypatch, mod, {
            1: step('update_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        result = migrate(mod)

        after = read_row('Main', 'Emotion')
        assert after.value == raw
        assert after.id == before.id
        assert result.rows_written == 0
        assert result.rows_unchanged == 1

    def test_an_emptied_empty_map_is_not_deleted(self, monkeypatch, mod):
        write_mod()
        raw = write_row('Main', 'Emotion', b'\x80')
        before = read_row('Main', 'Emotion')
        use_chain(monkeypatch, mod, {
            1: step('update_clear', {'Main_Emotion': ('Main', 'Emotion')}, 'Main_Emotion.clear()'),
        })

        result = migrate(mod)

        # the empty map and a deleted row read the same, so an update that
        # empties an empty map leaves the row where it is
        after = read_row('Main', 'Emotion')
        assert after.value == raw
        assert after.id == before.id
        assert result.rows_written == 0
        assert result.rows_unchanged == 1

    def test_a_row_without_content_is_created_by_an_update(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_create', {'Main_HpControl': ('Main', 'HpControl')},
                    "Main_HpControl['UseHpBalance'] = True"),
        })

        migrate(mod)

        assert row_value('Main', 'HpControl') == {'UseHpBalance': True}

    def test_two_versions_hand_the_same_dict_on(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Mode': 'do_not_use'})
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'"),
            2: step('update_distance', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['DistanceToBoss'] = '1_grid_to_boss' "
                    "if Main_Submarine.get('Mode') == 'hunt_only' else '2_grid_to_boss'"),
        })

        migrate(mod)

        assert row_value('Main', 'Submarine') == {
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        }

    def test_an_intermediate_version_may_leave_a_temporary_arg(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_temp', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Temp'] = 'x'"),
            2: step('update_final', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion.pop('Temp', None)",
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate(mod)

        # the model of the row drops an arg it does not declare, so an arg only
        # an intermediate version needed does not reach the config
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}


class TestOneVersionManyFunctions:
    """
    A version file holds several update functions, and the version runs them all.
    """

    def test_every_function_of_a_version_runs_in_index_order(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        events = []
        source = (
            "def update_emotion(Main_Emotion: dict) -> None:\n"
            "    events.append('emotion')\n"
            "    Main_Emotion['Mode'] = 'calculate_ignore'\n"
            "\n"
            "def update_submarine(Main_Submarine: dict) -> None:\n"
            "    events.append('submarine')\n"
            "    Main_Submarine['Mode'] = 'hunt_only'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [
                ('update_emotion', {'Main_Emotion': ('Main', 'Emotion')}),
                ('update_submarine', {'Main_Submarine': ('Main', 'Submarine')}),
            ]),
        }, context={'events': events})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_emotion: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" v1 update_submarine: add Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        # the entry order of the index is the order of the functions
        assert events == ['emotion', 'submarine']
        assert result.versions == (1,)
        assert result.rows_written == 2
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert row_value('Main', 'Submarine') == {'Fleet': 2, 'Mode': 'hunt_only'}

    def test_a_function_sees_the_change_of_the_function_before_it(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Mode': 'do_not_use'})
        source = (
            "def update_mode(Main_Submarine: dict) -> None:\n"
            "    Main_Submarine['Mode'] = 'hunt_only'\n"
            "\n"
            "def update_distance(Main_Submarine: dict) -> None:\n"
            "    Main_Submarine['DistanceToBoss'] = (\n"
            "        '1_grid_to_boss' if Main_Submarine.get('Mode') == 'hunt_only' else '2_grid_to_boss')\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [
                ('update_mode', {'Main_Submarine': ('Main', 'Submarine')}),
                ('update_distance', {'Main_Submarine': ('Main', 'Submarine')}),
            ]),
        })

        migrate(mod)

        # both functions of the version received the same dict, so the second
        # one reads what the first one wrote
        assert row_value('Main', 'Submarine') == {
            'Mode': 'hunt_only',
            'DistanceToBoss': '1_grid_to_boss',
        }

    def test_a_failing_function_does_not_stop_the_next_one(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        events = []
        source = (
            "def update_bad(Main_Emotion: dict) -> None:\n"
            "    events.append('bad')\n"
            "    raise ValueError('boom')\n"
            "\n"
            "def update_good(Main_Submarine: dict) -> None:\n"
            "    events.append('good')\n"
            "    Main_Submarine['Mode'] = 'hunt_only'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [
                ('update_bad', {'Main_Emotion': ('Main', 'Emotion')}),
                ('update_good', {'Main_Submarine': ('Main', 'Submarine')}),
            ]),
        }, context={'events': events})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _update/v1.py: update_bad() raised: ValueError: boom
INFO | [ConfigMigration] ":memory:" v1 update_good: add Main.Submarine.Mode='hunt_only'
WARNING | [ConfigMigration] ":memory:" v1: failed
WARNING | [ConfigMigration] ":memory:" is left at version 0: no update file could run
"""
        # the failed function only fails its version: the next function of the
        # same file still runs, and nothing is written because the version as a
        # whole did not run
        assert events == ['bad', 'good']
        assert result.status == 'skipped'
        assert read_version() is None
        assert row_value('Main', 'Submarine') == {'Fleet': 2}


class TestChangeLog:
    """
    A function reports every arg it changed, one line per arg.
    """

    def test_a_nested_change_is_reported_by_its_full_path(self, monkeypatch, mod):
        write_mod()
        write_row('Legacy', 'Retirement', {'Nested': {'Enable': False, 'Keep': 'custom'}})
        use_chain(monkeypatch, mod, {
            1: step('update_nested', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    "Legacy_Retirement['Nested']['Enable'] = True"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_nested: set Legacy.Retirement.Nested.Enable=True
WARNING | Legacy.Retirement has no model, the row is stored the way the update wrote it
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.rows_written == 1
        # the sibling of the nested value is untouched
        assert row_value('Legacy', 'Retirement') == {'Nested': {'Enable': True, 'Keep': 'custom'}}

    def test_the_changes_of_one_function_are_sorted_by_path(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Submarine', {'Mode': 'do_not_use'})
        use_chain(monkeypatch, mod, {
            1: step('update_both', {'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Submarine['Mode'] = 'hunt_only'",
                    "Main_Submarine['DistanceToBoss'] = '1_grid_to_boss'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        # the patch walk visits the keys of a level in the order of a set, the
        # log sorts them so the same change writes the same lines
        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_both: add Main.Submarine.DistanceToBoss='1_grid_to_boss'
INFO | [ConfigMigration] ":memory:" v1 update_both: set Main.Submarine.Mode='hunt_only'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.rows_written == 1

    def test_a_key_that_is_not_a_string_is_reported_as_text(self, monkeypatch, mod):
        write_mod()
        write_row('Legacy', 'Retirement', {1: 'old'})
        use_chain(monkeypatch, mod, {
            1: step('update_key', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    "Legacy_Retirement[1] = 'new'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_key: set Legacy.Retirement.1='new'
WARNING | Legacy.Retirement has no model, the row is stored the way the update wrote it
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.rows_written == 1


class TestLenient:
    """
    A function that breaks the contract is reported, and the chain still runs.
    """

    def test_a_returned_value_is_ignored(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (
                "def update_bad(Main_Emotion: dict) -> dict:\n"
                "    Main_Emotion['Mode'] = 'calculate_ignore'\n"
                "    return Main_Emotion\n",
                [('update_bad', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _update/v1.py: update_bad() returned dict, the value is ignored
INFO | [ConfigMigration] ":memory:" v1 update_bad: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert read_version().version == 1

    def test_a_group_without_a_model_is_stored_as_the_update_wrote_it(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_ghost', {'Main_Ghost': ('Main', 'Ghost')},
                    "Main_Ghost['Mode'] = 'ghost'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_ghost: add Main.Ghost.Mode='ghost'
WARNING | Main.Ghost has no model, the row is stored the way the update wrote it
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Ghost') == {'Mode': 'ghost'}

    def test_an_arg_the_model_does_not_declare_is_dropped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_typo', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mod'] = 'calculate'",
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate(mod)

        # the model of the row is what gets stored, an arg it does not declare
        # has no field to be written to
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_function_whose_arguments_do_not_match_the_index_is_skipped(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (
                "def update_one(Main_Emotion: dict) -> None:\n"
                "    Main_Emotion['Mode'] = 'calculate'\n",
                [('update_one', {'Main_Fleet': ('Main', 'Fleet1')})],
            ),
            2: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | _update/v1.py: update_one() was not run, TypeError: {TYPE_ERROR}
WARNING | [ConfigMigration] ":memory:" v1: failed
INFO | [ConfigMigration] ":memory:" v2 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 2
"""
        assert result.versions == (2,)
        assert result.to_version == 2
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_a_failing_version_is_not_marked_as_applied(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'StopCondition', {'OilLimit': 1000})
        use_chain(monkeypatch, mod, {
            1: step('update_one', {'Main_StopCondition': ('Main', 'StopCondition')},
                    "Main_StopCondition['OilLimit'] = 2000"),
            2: (
                "def update_two(Main_StopCondition: dict) -> None:\n"
                "    Main_StopCondition['RunCount'] = 5\n"
                "    raise ValueError('boom')\n",
                [('update_two', {'Main_StopCondition': ('Main', 'StopCondition')})],
            ),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_one: set Main.StopCondition.OilLimit=2000
WARNING | _update/v2.py: update_two() raised: ValueError: boom
INFO | [ConfigMigration] ":memory:" v2 update_two: add Main.StopCondition.RunCount=5
WARNING | [ConfigMigration] ":memory:" v2: failed
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.versions == (1,)
        assert result.to_version == 1
        assert read_version().version == 1
        # a version that fails is not stamped, its partial change is still part
        # of the dicts the chain hands on
        assert row_value('Main', 'StopCondition') == {'OilLimit': 2000, 'RunCount': 5}

    def test_a_version_whose_function_is_missing_does_not_advance(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: ('def update_other() -> None:\n    pass\n', [('update_missing', {})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _update/v1.py: no function "update_missing", the entry is skipped
WARNING | [ConfigMigration] ":memory:" v1: failed
WARNING | [ConfigMigration] ":memory:" is left at version 0: no update file could run
"""
        assert result.status == 'skipped'
        assert result.reason == 'no update file could run'
        assert read_version() is None

    def test_an_async_function_is_not_run(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: (
                "async def update_async(Main_Emotion: dict) -> None:\n"
                "    Main_Emotion['Mode'] = 'calculate_ignore'\n",
                [('update_async', {'Main_Emotion': ('Main', 'Emotion')})],
            ),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _update/v1.py: update_async() returned coroutine, the value is ignored
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}


class TestData:
    """
    Broken and retired rows are handled at the end of the chain.
    """

    def test_a_broken_declared_row_is_read_as_empty(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', b'not msgpack')
        use_chain(monkeypatch, mod, {
            1: step('update_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | Main.Emotion is stored as an unreadable value, read as an empty row: {DECODE_ERROR}
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        # the value no reader could use is read as an empty row, and the row of
        # this run replaces it
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert read_version().version == 1

    def test_a_broken_declared_row_accepts_the_value_of_the_update(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', b'not msgpack')
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | Main.Emotion is stored as an unreadable value, read as an empty row: {DECODE_ERROR}
INFO | [ConfigMigration] ":memory:" v1 update_mode: add Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}

    def test_an_unrelated_broken_row_is_not_read(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('General', 'Retirement', b'not msgpack')
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_mode: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert read_row('General', 'Retirement').value == b'not msgpack'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)

    def test_content_in_a_group_without_a_model_is_written_as_is(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Legacy', 'Retirement', {'RetireMode': 'old_retire'})
        use_chain(monkeypatch, mod, {
            1: step('update_legacy', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    "Legacy_Retirement['RetireMode'] = 'enhance'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_legacy: set Legacy.Retirement.RetireMode='enhance'
WARNING | Legacy.Retirement has no model, the row is stored the way the update wrote it
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert row_value('Legacy', 'Retirement') == {'RetireMode': 'enhance'}

    def test_clearing_a_group_without_a_model_writes_the_empty_map(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Legacy', 'Retirement', {'RetireMode': 'old_retire'})
        use_chain(monkeypatch, mod, {
            1: step('update_legacy', {'Legacy_Retirement': ('Legacy', 'Retirement')},
                    'Legacy_Retirement.clear()'),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_legacy: del Legacy.Retirement.RetireMode
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        # an undeclared row is still a row: clearing it stores the empty map
        assert read_row('Legacy', 'Retirement').value == b'\x80'
        assert result.rows_written == 1

    def test_an_explicit_default_is_normalized_to_the_empty_map(self, monkeypatch, mod):
        write_mod()
        # a writer that does not omit defaults stores every field, this row
        # holds the default of Mode and nothing else
        write_row('Main', 'Emotion', {'Mode': 'calculate'})
        use_chain(monkeypatch, mod, {
            1: step('update_nothing', {'Main_Emotion': ('Main', 'Emotion')}),
        })

        result = migrate(mod)

        # the row is encoded by the model, which leaves a field at its default
        # out, so the same setting is stored in its smaller form
        assert read_row('Main', 'Emotion').value == b'\x80'
        assert result.rows_written == 1

    def test_an_invalid_stored_value_is_normalized(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'StopCondition', {'RunCount': 'many'})
        use_chain(monkeypatch, mod, {
            1: step('update_nothing', {'Main_StopCondition': ('Main', 'StopCondition')}),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | Config data inconsistent at ":memory:" Main.StopCondition: Expected `int`, got `str` - at `$.RunCount`
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert result.rows_written == 1
        # the row is validated and encoded by the model of the config, so a
        # value the model refuses becomes the model default
        assert row_value('Main', 'StopCondition') == {}
        assert read_version().version == 1

    def test_a_written_invalid_value_falls_back_to_the_default(self, monkeypatch, mod):
        write_mod()
        write_row('OpsiGeneral', 'OpsiGeneral', {'OilLimit': 1000})
        use_chain(monkeypatch, mod, {
            1: step('update_oil', {'OpsiGeneral_OpsiGeneral': ('OpsiGeneral', 'OpsiGeneral')},
                    "OpsiGeneral_OpsiGeneral['OilLimit'] = 0"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_oil: set OpsiGeneral.OpsiGeneral.OilLimit=0
WARNING | Config data inconsistent at ":memory:" OpsiGeneral.OpsiGeneral: Expected `int` >= 500 - at `$.OilLimit`
INFO | [ConfigMigration] ":memory:" 0 -> 1
"""
        assert result.status == 'migrated'
        assert read_version().version == 1
        assert row_value('OpsiGeneral', 'OpsiGeneral') == {}


class TestTransaction:
    """
    The chain runs under one exclusive transaction and writes once, at its end.
    """

    def test_the_chain_runs_under_an_exclusive_transaction(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        calls = []
        original = AlasioTable.exclusive_transaction

        def spy(self):
            calls.append(self.TABLE_NAME)
            return original(self)

        monkeypatch.setattr(AlasioTable, 'exclusive_transaction', spy)
        monkeypatch.setattr(
            AlasioTable, 'immediate_transaction',
            lambda self: pytest.fail('a migration must take the exclusive lock'))

        migrate(mod)

        assert calls == ['config']

    def test_scripts_load_before_the_exclusive_lock(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })
        original = AlasioTable.exclusive_transaction

        def spy(self):
            events.append('lock')
            return original(self)

        monkeypatch.setattr(AlasioTable, 'exclusive_transaction', spy)
        migrate(mod)

        assert events == ['v1.py', 'lock']

    def test_every_declared_row_is_read_in_one_query(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_row('Main', 'Submarine', {'Fleet': 2})
        use_chain(monkeypatch, mod, {
            1: step('update_both',
                    {'Main_Emotion': ('Main', 'Emotion'), 'Main_Submarine': ('Main', 'Submarine')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'",
                    "Main_Submarine['Mode'] = 'hunt_only'"),
        })

        calls = []
        original = AlasioConfigTable.read_rows

        def spy(self, events, _cursor_=None):
            calls.append(len(events))
            return original(self, events, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioConfigTable, 'read_rows', spy)
        migrate(mod)

        assert calls == [2]

    def test_the_preflight_reads_the_state_on_one_cursor(self, monkeypatch, mod):
        write_mod()
        write_version(2)
        write_row('Main', 'Submarine', {'DistanceToBoss': 1})

        calls = []
        original = AlasioTable.cursor

        def spy(self, lazy=False):
            calls.append(self.TABLE_NAME)
            return original(self, lazy=lazy)

        monkeypatch.setattr(AlasioTable, 'cursor', spy)
        migrate(mod)

        # the version record and the mod key of the preflight share one cursor;
        # everything after the lock reuses the cursor of the transaction
        assert calls == ['alasio']

    def test_no_write_before_the_chain_ends(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        events = []
        source = update_source('update_step', {'Main_Emotion': ('Main', 'Emotion')},
                               ["events.append('step')", "Main_Emotion['Mode'] = 'calculate_ignore'"])
        use_chain(monkeypatch, mod, {
            1: (source, [('update_step', {'Main_Emotion': ('Main', 'Emotion')})]),
            2: (source, [('update_step', {'Main_Emotion': ('Main', 'Emotion')})]),
        }, context={'events': events})
        original = AlasioTable.upsert_row

        def spy(self, rows, *args, **kwargs):
            events.append('write')
            return original(self, rows, *args, **kwargs)

        monkeypatch.setattr(AlasioTable, 'upsert_row', spy)
        migrate(mod)

        assert events == ['step', 'step', 'write', 'write']

    def test_the_library_version_is_preserved(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        write_version(0, alasio_version=2)
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate(mod)

        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=2)


class TestOwnership:
    """
    A config that records another mod is left alone.
    """

    def test_a_config_without_a_record_runs_from_zero(self, mod):
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_main_emotion: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 3
"""
        assert result.status == 'migrated'
        assert result.from_version == 0
        assert row_value('Main', 'Emotion') == {'Mode': 'calculate_ignore'}
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_a_config_of_another_mod_is_left_alone(self, mod):
        write_mod('other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: it belongs to mod "other_mod"
"""
        assert result.status == 'skipped'
        assert result.reason == 'it belongs to mod "other_mod"'
        assert read_version() is None
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_version_record_of_another_mod_is_left_alone(self, mod):
        write_version(1, mod='other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: its version record belongs to mod "other_mod"
"""
        assert result.status == 'skipped'
        assert result.reason == 'its version record belongs to mod "other_mod"'
        assert read_version().version == 1

    def test_the_version_record_may_name_the_owner_alone(self, monkeypatch, mod):
        write_version(0)
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate(mod)

        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)

    def test_the_mod_key_may_name_the_owner_alone(self, monkeypatch, mod):
        write_mod()
        write_version(0, mod='')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('update_mode', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 'calculate_ignore'"),
        })

        migrate(mod)

        assert read_version() == ConfigVersion(mod=MOD_NAME, version=1, alasio_version=0)


class TestOldConfig:
    """
    A config created before the versions were recorded joins the chain as one of
    the mod it names, at version 0 of both chains.
    """

    def test_a_config_with_a_mod_key_and_no_record_runs_from_zero(self, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
INFO | [ConfigMigration] ":memory:" v1 update_main_emotion: set Main.Emotion.Mode='calculate_ignore'
INFO | [ConfigMigration] ":memory:" 0 -> 3
"""
        assert result.status == 'migrated'
        assert result.from_version == 0
        # the record of the run names the mod the config already named
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_a_config_with_nothing_recorded_is_taken_as_this_mod(self, mod):
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        result = migrate(mod)

        assert result.status == 'migrated'
        assert read_version() == ConfigVersion(mod=MOD_NAME, version=3, alasio_version=0)

    def test_an_old_config_without_a_chain_is_still_up_to_date(self, monkeypatch, mod):
        """No chain and no record: the config is left alone, nothing is written"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_index(monkeypatch, mod, {})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == ''
        assert result.status == 'up_to_date'
        assert read_version() is None

    def test_an_old_config_of_another_mod_is_left_alone(self, mod):
        """The Mod key of an old config still decides whose config it is"""
        write_mod('other_mod')
        write_row('Main', 'Emotion', {'Mode': 'ignore'})

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | [ConfigMigration] ":memory:" is left as it is: it belongs to mod "other_mod"
"""
        assert result.status == 'skipped'
        assert read_version() is None
