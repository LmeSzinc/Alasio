"""
Tests for the deploy entry: one run directory, one config folder, and the server
each config names in its Type field.

The servers of the configs are faked on the registry, the readers are real, so
the tests check what the entry decides: which server a file goes to, what the
plan refuses before anything runs, and the exit code of the command line. The
generation of a repo and its publication are the job of the servers and are
covered by their own tests.
"""

import importlib
import os
import sys

import pytest
import trio

import alasio.deploy_dev.git_over_cdn.run as git_run
import alasio.deploy_dev.main as main_module
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.main import DeployServer, RunError
from alasio.deploy_dev.pack_server.gate import RunDirError, check_run_dir
from alasio.deploy_dev.pack_server.model import STEP_GENERATE, STEP_UPLOAD, ConfigError, PackRepoConfig, RunSteps
from alasio.deploy_dev.pack_server.publish.lock import ChannelLock
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import use_memory_lock

pytestmark = [
    pytest.mark.parallel,
]

PACK_FILE = 'LmeSzinc_AzurLaneAutoScript_master.yaml'
GIT_FILE = 'LmeSzinc_StarRailCopilot_master.yaml'
THIRD = 'LmeSzinc_Alasio_master.yaml'

PACK_CONTENT = """\
Type: pack
Repo:
  Remote: https://github.com/LmeSzinc/AzurLaneAutoScript
  Author: LmeSzinc
  Repo: AzurLaneAutoScript
  Branch: master
"""

GIT_CONTENT = """\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/StarRailCopilot
  Author: LmeSzinc
  Repo: StarRailCopilot
  Branch: master
"""
START_LOG = """\
+==================================================================================================+
|                                              START                                               |
+==================================================================================================+
INFO | START
"""


@pytest.fixture
def run_dir(fs, monkeypatch):
    """
    A run directory of the deploy entry in the fake filesystem.

    The lock of a channel is swapped for the in-memory lock of the tests, see
    MemoryLock of the pack server conftest.

    Returns:
        PathStr: Absolute path of the run directory
    """
    root = PathStr.new(fs.root_dir.path).joinpath('deploy')
    fs.create_dir(root)
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)
    use_memory_lock(monkeypatch)
    return root


def config_folder(run_dir):
    """
    Folder of the config files of the run directory.

    Args:
        run_dir (str): Run directory

    Returns:
        str: Path of the config folder
    """
    return f'{run_dir}/config'


def workspace_of(run_dir, name):
    """
    Folder of a workspace in the run directory.

    Args:
        run_dir (str): Run directory
        name (str): Name of the workspace

    Returns:
        PathStr: {run directory}/pack/{name}
    """
    return PathStr.new(run_dir).joinpath('pack').joinpath(name)


def write_config(run_dir, name, content):
    """
    Write a config file into the config folder of the run directory.

    Args:
        run_dir (str): Run directory
        name (str): File name of the config
        content (str): Yaml text of the config
    """
    folder = config_folder(run_dir)
    os.makedirs(folder, exist_ok=True)
    with open(f'{folder}/{name}', 'w', encoding='utf-8') as f:
        f.write(content)


def make_pack(run_dir, name=PACK_FILE, repo='AzurLaneAutoScript', branch='master'):
    """
    Write a valid pack config of a repo.

    Args:
        run_dir (str): Run directory
        name (str): File name of the config. Defaults to PACK_FILE
        repo (str): Repo name. Defaults to 'AzurLaneAutoScript'
        branch (str): Branch name. Defaults to 'master'
    """
    content = PACK_CONTENT.replace('AzurLaneAutoScript', repo).replace(
        'Branch: master', f'Branch: {branch}')
    write_config(run_dir, name, content)


def make_git(run_dir, name=GIT_FILE, repo='StarRailCopilot', branch='master'):
    """
    Write a valid git-over-cdn config of a repo.

    Args:
        run_dir (str): Run directory
        name (str): File name of the config. Defaults to GIT_FILE
        repo (str): Repo name. Defaults to 'StarRailCopilot'
        branch (str): Branch name. Defaults to 'master'
    """
    content = GIT_CONTENT.replace('StarRailCopilot', repo).replace(
        'Branch: master', f'Branch: {branch}')
    write_config(run_dir, name, content)


def fake_run(calls, fail=()):
    """
    Build a fake run for one Type, recording every config object it is given.

    Args:
        calls (list): Record of the steps of the test
        fail (Iterable[str]): Repo names whose run fails. Defaults to ()

    Returns:
        type: Fake class to put in SERVERS
    """

    class FakeRun:
        def __init__(self, config, client=None):
            self.config = config
            self.client = client

        async def run_config(self, steps=None):
            config = self.config
            name = config.data.Repo.Repo
            if name in fail:
                raise RuntimeError(f'fake failure of "{name}"')
            calls.append((config.data.Type, name, steps))
            return f'result {name}'

    return FakeRun


def use_servers(monkeypatch, calls, fail=()):
    """
    Replace the run of both Types, keep the readers real.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        calls (list): Record of the steps of the test
        fail (Iterable[str]): Repo names whose run fails. Defaults to ()
    """
    for kind, reader in ((PackRepoConfig.TYPE, PackRepoConfig), (GitOverCdnConfig.TYPE, GitOverCdnConfig)):
        monkeypatch.setitem(main_module.SERVERS, kind, (reader, fake_run(calls, fail)))


class TestIterConfig:
    """The classification of the config files, before any model reads them."""

    def test_both_halves(self, fs, run_dir):
        """Every yaml file is named with its Type, sorted, no template."""
        make_pack(run_dir)
        make_git(run_dir)
        # a pack config written before the field existed
        write_config(run_dir, THIRD, PACK_CONTENT.replace('AzurLaneAutoScript', 'Alasio').replace(
            'Type: pack\n', ''))
        with logger.mock_capture_writer() as capture:
            PackRepoConfig.write_template()
            GitOverCdnConfig.write_template()
        assert capture.concat() == f"""\
INFO | Write config {run_dir}/config/template.yaml
INFO | Write config {run_dir}/config/template_git.yaml
"""
        assert list(DeployServer().iter_config()) == [
            (THIRD, 'pack'), (PACK_FILE, 'pack'), (GIT_FILE, 'git')]

    def test_no_folder(self, fs, run_dir):
        """A run directory without a config folder has no config."""
        assert list(DeployServer().iter_config()) == []

    def test_only_yaml_files_are_configs(self, fs, run_dir):
        """A note, the tmp file of an interrupted write and a folder are not configs."""
        make_pack(run_dir)
        # a file that is not a yaml file, e.g. a note of the operator
        fs.create_file(f'{run_dir}/config/notes.txt', contents='')
        # the tmp file of an interrupted write, an incomplete config
        fs.create_file(f'{run_dir}/config/{PACK_FILE}.abcd1234.tmp', contents='')
        # a folder that is named like a config
        fs.create_dir(f'{run_dir}/config/folder.yaml')
        assert list(DeployServer().iter_config()) == [(PACK_FILE, 'pack')]

    def test_an_unknown_type_is_reported(self, fs, run_dir):
        """A file that cannot be classified stops the enumeration."""
        write_config(run_dir, 'broken.yaml', 'Type: wheel\n')
        with pytest.raises(ConfigError, match='Unknown Type'):
            list(DeployServer().iter_config())

    def test_a_broken_yaml_is_reported(self, fs, run_dir):
        """A file that is not readable yaml is reported, not skipped."""
        write_config(run_dir, 'broken.yaml', 'Lookback: [unclosed\n')
        with pytest.raises(ConfigError, match='not readable yaml'):
            list(DeployServer().iter_config())


class TestConfigs:
    """The cached list: every config read once, with the reader of its Type."""

    def test_the_readers_of_each_type(self, fs, run_dir):
        """Each file is read by the reader of its Type, and only that one."""
        make_pack(run_dir)
        make_git(run_dir)
        configs = DeployServer().configs
        assert [(file, kind, type(config)) for file, kind, config in configs] == [
            (PACK_FILE, 'pack', PackRepoConfig),
            (GIT_FILE, 'git', GitOverCdnConfig),
        ]
        assert configs[0][2].data.Repo.Repo == 'AzurLaneAutoScript'
        assert configs[1][2].data.Repo.Repo == 'StarRailCopilot'

    def test_the_scan_runs_once(self, fs, run_dir):
        """The folder is scanned and every file is read once per instance.

        The list is cached: a second read of `configs` on the same instance is
        the same list, and an edit of a file after the first read does not
        reach the run.
        """
        make_pack(run_dir)
        server = DeployServer()
        configs = server.configs
        make_pack(run_dir, repo='Alasio')
        assert server.configs is configs
        assert configs[0][2].data.Repo.Repo == 'AzurLaneAutoScript'

    def test_each_instance_reads_its_own(self, fs, run_dir):
        """A new instance scans again: the next run sees the current files."""
        make_pack(run_dir)
        first = DeployServer().configs
        make_pack(run_dir, repo='Alasio')
        second = DeployServer().configs
        assert first[0][2].data.Repo.Repo == 'AzurLaneAutoScript'
        assert second[0][2].data.Repo.Repo == 'Alasio'

    def test_a_value_the_operator_has_to_edit(self, fs, run_dir):
        """A config the reader refuses fails in the scan, before anything runs."""
        write_config(run_dir, PACK_FILE, 'Type: pack\nRepo:\n  Repo: AzurLaneAutoScript\n')
        with pytest.raises(ConfigError, match='Empty Author'):
            DeployServer().configs

    def test_a_workspace_name_of_two_folders(self, fs, run_dir):
        """A branch that is not a single path component fails in the scan."""
        make_pack(run_dir, branch='feature/x')
        with pytest.raises(ConfigError, match='Invalid workspace name'):
            DeployServer().configs

    def test_a_config_file_that_cannot_name_a_clone(self, fs, run_dir):
        """A file that is all suffix has no name for the folder of its clone, and fails in the scan."""
        write_config(run_dir, '.yaml', PACK_CONTENT)
        with pytest.raises(ConfigError, match='cannot name the clone folder'):
            DeployServer().configs

    def test_a_failed_scan_is_not_cached(self, fs, run_dir):
        """A folder that is refused is checked again by the next read."""
        write_config(run_dir, PACK_FILE, 'Type: pack\nRepo:\n  Repo: AzurLaneAutoScript\n')
        server = DeployServer()
        with pytest.raises(ConfigError, match='Empty Author'):
            server.configs
        make_pack(run_dir)
        assert len(server.configs) == 1


class TestSelect:
    """The configs of one call, picked out of the cached list."""

    def test_every_config(self, fs, run_dir):
        """Without names the call gets every config, in the order of the folder."""
        make_pack(run_dir)
        make_git(run_dir)
        assert [(file, kind) for file, kind, _ in DeployServer().select()] == [
            (PACK_FILE, 'pack'), (GIT_FILE, 'git')]

    def test_the_selected_files(self, fs, run_dir):
        """A caller that names its files gets those, in the order of the folder."""
        make_pack(run_dir)
        make_git(run_dir)
        selected = DeployServer().select([GIT_FILE])
        assert [(file, kind) for file, kind, _ in selected] == [(GIT_FILE, 'git')]

    def test_the_selection_is_the_cached_list(self, fs, run_dir):
        """The selected configs are the objects of `configs`, not a second read."""
        make_pack(run_dir)
        server = DeployServer()
        configs = server.configs
        assert server.select()[0][2] is configs[0][2]

    def test_a_file_that_is_not_a_config(self, fs, run_dir):
        """A name that is not a config of the run directory is refused."""
        make_pack(run_dir)
        with pytest.raises(ConfigError, match='No config named "missing.yaml"'):
            DeployServer().select(['missing.yaml'])


class TestCheckWorkspaceUnique:
    """Two configs that write one output folder: neither of them runs."""

    def test_two_files_one_folder(self, fs, run_dir):
        """The error names the folder and both files, and logs one line per group."""
        make_pack(run_dir)
        # the same repo and branch, written as a git config
        make_git(run_dir, name=GIT_FILE, repo='AzurLaneAutoScript')
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError) as e:
                DeployServer().configs
        message = str(e.value)
        assert 'LmeSzinc_AzurLaneAutoScript_master' in message
        assert PACK_FILE in message
        assert GIT_FILE in message
        assert '1 output folder(s) are written by more than one config' in message
        assert capture.concat() == (
            f'ERROR | Duplicate output folder "LmeSzinc_AzurLaneAutoScript_master" '
            f'is written by "{PACK_FILE}", "{GIT_FILE}"\n')

    def test_nothing_runs(self, fs, run_dir, monkeypatch):
        """The run stops before the first config, the previous generation keeps serving."""
        make_pack(run_dir)
        make_git(run_dir, name=GIT_FILE, repo='AzurLaneAutoScript')
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError, match='more than one config'):
                _run(DeployServer().run())
        assert calls == []

    def test_two_groups_are_reported_together(self, fs, run_dir):
        """Every conflicting folder of the scan is named in the same error."""
        make_pack(run_dir, name='a.yaml', repo='Alasio')
        make_git(run_dir, name='b.yaml', repo='Alasio')
        make_pack(run_dir, name='c.yaml', repo='AzurLaneAutoScript')
        make_git(run_dir, name='d.yaml', repo='StarRailCopilot')
        make_git(run_dir, name='e.yaml', repo='AzurLaneAutoScript')
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError) as e:
                DeployServer().configs
        message = str(e.value)
        assert '2 output folder(s)' in message
        assert 'LmeSzinc_Alasio_master' in message
        assert 'LmeSzinc_AzurLaneAutoScript_master' in message

    def test_different_folders(self, fs, run_dir):
        """Two configs of different branches write two folders, and the scan passes."""
        make_pack(run_dir, name='a.yaml', branch='master')
        make_git(run_dir, name='b.yaml', repo='AzurLaneAutoScript', branch='dev')
        assert len(DeployServer().configs) == 2

    @pytest.mark.skipif(
        os.path.normcase('A') != os.path.normcase('a'),
        reason='the file system of this machine tells the case of a name apart')
    def test_the_case_of_a_name(self, fs, run_dir):
        """A file system that ignores the case writes two names into one folder."""
        make_pack(run_dir, name='a.yaml', repo='Alasio')
        make_git(run_dir, name='b.yaml', repo='alasio')
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError, match='more than one config'):
                DeployServer().configs


class TestRunConfig:
    """One config, its lock, and the run of its Type."""

    def test_the_lock_is_held_around_the_run(self, fs, run_dir, monkeypatch):
        """The run runs under the lock of the channel, and the lock is released after."""
        make_pack(run_dir)
        plan = DeployServer().configs
        held = []

        class LockedRun:
            def __init__(self, config, client=None):
                pass

            async def run_config(self, steps=None):
                held.append(ChannelLock('LmeSzinc_AzurLaneAutoScript_master').is_locked)
                return 'done'

        monkeypatch.setitem(
            main_module.SERVERS, 'pack', (PackRepoConfig, LockedRun))
        result = None

        async def call():
            nonlocal result
            result = await DeployServer().run_config(*plan[0])

        trio.run(call)
        assert result == 'done'
        assert held == [True]
        assert not ChannelLock('LmeSzinc_AzurLaneAutoScript_master').is_locked

    def test_an_existing_workspace_is_written(self, fs, run_dir, monkeypatch):
        """The folder of the previous generation is written by the run of the config."""
        make_pack(run_dir, repo='AzurLaneAutoScript')
        workspace = workspace_of(run_dir, 'LmeSzinc_AzurLaneAutoScript_master')
        fs.create_dir(workspace)
        fs.create_file(workspace.joinpath('manifest.json'), contents='{}')
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            _run(DeployServer().run())
        assert capture.concat() == f"""\
INFO | Write config {run_dir}/config/template.yaml
INFO | Write config {run_dir}/config/template_git.yaml
INFO | Write config {run_dir}/config/LmeSzinc_AzurLaneAutoScript_master.yaml
INFO | Running 1 config of "{run_dir}"
+==================================================================================================+
|                  RUNNING PACK CONFIG "LMESZINC_AZURLANEAUTOSCRIPT_MASTER.YAML"                   |
+==================================================================================================+
INFO | RUNNING PACK CONFIG "LMESZINC_AZURLANEAUTOSCRIPT_MASTER.YAML"
INFO | Config "LmeSzinc_AzurLaneAutoScript_master.yaml" done
INFO | Ran 1 config: 1 done, 0 failed
"""
        assert [(kind, repo) for kind, repo, _ in calls] == [('pack', 'AzurLaneAutoScript')]


def _run(awaitable):
    """
    Run one awaitable on a trio loop.

    Args:
        awaitable: Coroutine of the test

    Returns:
        Any: What the coroutine returned
    """
    return trio.run(lambda: awaitable)


class TestRun:
    """The run of the whole directory."""

    def test_both_servers(self, fs, run_dir, monkeypatch):
        """Each config goes to the server of its Type, in the order of the files."""
        make_pack(run_dir)
        make_git(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            results = _run(DeployServer().run())
        assert calls == [
            ('pack', 'AzurLaneAutoScript', None),
            ('git', 'StarRailCopilot', None),
        ]
        assert results == ['result AzurLaneAutoScript', 'result StarRailCopilot']
        log = capture.concat()
        assert 'Running 2 configs of' in log
        assert f'RUNNING PACK CONFIG "{PACK_FILE.upper()}"' in log
        assert f'RUNNING GIT CONFIG "{GIT_FILE.upper()}"' in log
        assert 'Ran 2 configs: 2 done, 0 failed' in log

    def test_one_config_of_the_directory(self, fs, run_dir, monkeypatch):
        """Only the config of the call runs, the others of the folder are left alone."""
        make_pack(run_dir)
        make_git(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            results = _run(DeployServer().run(files=[GIT_FILE]))
        assert calls == [('git', 'StarRailCopilot', None)]
        assert results == ['result StarRailCopilot']
        log = capture.concat()
        assert 'Running 1 config of' in log
        assert GIT_FILE.upper() in log
        assert PACK_FILE.upper() not in log

    @pytest.mark.writes_log_file
    def test_each_config_writes_its_own_log_file(self, fs, run_dir, monkeypatch):
        """Every config writes a log file of its own, named after the config.

        The run of a config is thousands of lines: a failure of one config is
        read from its own file instead of from the log of the whole run, which
        the biggest config dominates.
        """
        make_pack(run_dir)
        make_git(run_dir)
        use_servers(monkeypatch, [])
        # no capture here: the capture writer replaces the writers of the process,
        # and the log files of the configs are what this test reads
        _run(DeployServer().run())

        folder = PathStr.new(run_dir).joinpath('log')
        names = sorted(folder.iter_filenames())
        pack_logs = [name for name in names if name.endswith('_LmeSzinc_AzurLaneAutoScript_master.txt')]
        git_logs = [name for name in names if name.endswith('_LmeSzinc_StarRailCopilot_master.txt')]
        assert len(pack_logs) == 1, names
        assert len(git_logs) == 1, names
        # the run itself has a log of its own, the two configs are apart from it
        assert len(names) == 3, names

        pack_text = folder.joinpath(pack_logs[0]).atomic_read_text()
        git_text = folder.joinpath(git_logs[0]).atomic_read_text()
        # the header line of a section is uppercased, and names the server
        assert f'RUNNING PACK CONFIG "{PACK_FILE.upper()}"' in pack_text
        assert GIT_FILE.upper() not in pack_text
        assert f'RUNNING GIT CONFIG "{GIT_FILE.upper()}"' in git_text
        assert PACK_FILE.upper() not in git_text

    def test_a_new_run_object_per_config(self, fs, run_dir, monkeypatch):
        """Every config gets a run object of its own: nothing is kept between them.

        The run class holds the config of one call and the client of the caller,
        so an instance per config is the whole of its state: a later config cannot
        see what an earlier one did through the entry.
        """
        make_pack(run_dir, name='a.yaml', repo='Alasio')
        make_pack(run_dir, name='b.yaml', repo='AzurLaneAutoScript')
        built = []
        served = []

        class RecordingRun:
            def __init__(self, config, client=None):
                self.config = config
                self.client = client
                built.append(self)

            async def run_config(self, steps=None):
                served.append(self)
                return 'done'

        monkeypatch.setitem(
            main_module.SERVERS, 'pack', (PackRepoConfig, RecordingRun))
        with logger.mock_capture_writer():
            _run(DeployServer().run())
        assert len(built) == 2
        # the instances are distinct, and each one ran exactly one config
        assert built[0] is not built[1]
        assert served == built

    def test_a_failed_config_does_not_stop_the_next(self, fs, run_dir, monkeypatch):
        """A failure a later run may fix is collected, the run fails at the end."""
        make_pack(run_dir)
        make_git(run_dir)
        calls = []
        use_servers(monkeypatch, calls, fail=('AzurLaneAutoScript',))
        with logger.mock_capture_writer():
            with pytest.raises(RunError) as e:
                _run(DeployServer().run())
        assert [file for file, _ in e.value.errors] == [PACK_FILE]
        assert [(kind, repo) for kind, repo, _ in calls] == [('git', 'StarRailCopilot')]

    def test_a_git_config_that_fell_back_is_refused(self, fs, run_dir, monkeypatch):
        """A git config whose values fell back stops the run before generating.

        A bad Driver drops Publish to an empty map; without the validation the
        run would generate and publish nowhere with exit code 0. The entry raises
        ConfigError and the workspace is not written.
        """
        write_config(run_dir, GIT_FILE, GIT_CONTENT + """\
Publish:
  cos-main:
    Driver: cosx
    Bucket: alasio-1250000000
    Region: ap-guangzhou
""")

        class NoClone:
            def __init__(self, config):
                raise AssertionError('the clone must not be built')

        monkeypatch.setattr(git_run, 'PackRepo', NoClone)
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError, match='Driver'):
                _run(DeployServer().run())
        workspace = workspace_of(run_dir, 'LmeSzinc_StarRailCopilot_master')
        assert not os.path.exists(str(workspace))

    def test_a_config_error_stops_the_next(self, fs, run_dir, monkeypatch):
        """A value the operator has to edit is not retried, the other configs do not run."""
        make_pack(run_dir, name='a.yaml', repo='Alasio')
        make_git(run_dir, name='b.yaml')

        class Broken:
            def __init__(self, config, client=None):
                pass

            async def run_config(self, steps=None):
                raise ConfigError('Empty Author')

        monkeypatch.setitem(main_module.SERVERS, 'pack', (PackRepoConfig, Broken))
        calls = []
        monkeypatch.setitem(
            main_module.SERVERS, 'git', (GitOverCdnConfig, fake_run(calls)))
        with logger.mock_capture_writer():
            with pytest.raises(ConfigError, match='Empty Author'):
                _run(DeployServer().run())
        assert calls == []

    def test_the_dry_run_reaches_the_server(self, fs, run_dir, monkeypatch):
        """--dry-run is passed on, and the server decides what it means."""
        make_pack(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer():
            _run(DeployServer().run(steps=RunSteps(dry_run=STEP_UPLOAD)))
        assert calls == [('pack', 'AzurLaneAutoScript', RunSteps(dry_run=STEP_UPLOAD))]

    def test_the_templates_of_both_servers(self, fs, run_dir, monkeypatch):
        """Both templates are written, and the second run leaves them alone."""
        make_pack(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            _run(DeployServer().run())
        log = capture.concat()
        assert f'INFO | Write config {run_dir}/config/template.yaml' in log
        assert f'INFO | Write config {run_dir}/config/template_git.yaml' in log
        with logger.mock_capture_writer() as capture:
            _run(DeployServer().run())
        assert 'Write config' not in capture.concat()

    def test_no_config(self, fs, run_dir, monkeypatch):
        """A run directory without a config writes both templates and runs nothing."""
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            assert _run(DeployServer().run()) == []
        assert calls == []
        assert capture.concat() == f"""\
INFO | Write config {run_dir}/config/template.yaml
INFO | Write config {run_dir}/config/template_git.yaml
WARNING | No config file in "{run_dir}/config", copy "template.yaml" or "template_git.yaml" to a config file and fill it
"""


class TestConfigUpdate:
    """A valid config file written by an older model is updated before it runs."""

    def test_an_old_pack_config_is_updated(self, fs, run_dir, monkeypatch):
        """A valid pack config gains the fields and help comments of the current model."""
        make_pack(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            _run(DeployServer().run())
        file = f'{run_dir}/config/{PACK_FILE}'
        expected = PackRepoConfig.from_source(
            PACK_CONTENT.encode('utf-8'), PACK_FILE).formatted_text()
        assert PathStr.new(file).atomic_read_text() == expected
        assert f'INFO | Write config {file}' in capture.concat()
        assert calls == [('pack', 'AzurLaneAutoScript', None)]

    def test_an_old_git_config_is_updated(self, fs, run_dir, monkeypatch):
        """A valid git config gains the fields and help comments of the current model."""
        make_git(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            _run(DeployServer().run())
        file = f'{run_dir}/config/{GIT_FILE}'
        expected = GitOverCdnConfig.from_source(
            GIT_CONTENT.encode('utf-8'), GIT_FILE).formatted_text()
        assert PathStr.new(file).atomic_read_text() == expected
        assert f'INFO | Write config {file}' in capture.concat()
        assert calls == [('git', 'StarRailCopilot', None)]

    def test_an_up_to_date_config_is_not_rewritten(self, fs, run_dir, monkeypatch):
        """A config already in the model format is left untouched and not logged."""
        text = PackRepoConfig.from_source(
            PACK_CONTENT.encode('utf-8'), PACK_FILE).formatted_text()
        write_config(run_dir, PACK_FILE, text)
        calls = []
        use_servers(monkeypatch, calls)
        file = f'{run_dir}/config/{PACK_FILE}'
        with logger.mock_capture_writer() as capture:
            _run(DeployServer().run())
        assert PathStr.new(file).atomic_read_text() == text
        assert f'Write config {file}' not in capture.concat()

    def test_only_the_selected_config_is_updated(self, fs, run_dir, monkeypatch):
        """--config updates the config of the call and leaves the others as written."""
        make_pack(run_dir)
        make_git(run_dir)
        calls = []
        use_servers(monkeypatch, calls)
        pack_path = PathStr.new(f'{run_dir}/config/{PACK_FILE}')
        git_path = PathStr.new(f'{run_dir}/config/{GIT_FILE}')
        with logger.mock_capture_writer():
            _run(DeployServer().run(files=[GIT_FILE]))
        assert git_path.atomic_read_text() == GitOverCdnConfig.from_source(
            GIT_CONTENT.encode('utf-8'), GIT_FILE).formatted_text()
        assert pack_path.atomic_read_text() == PACK_CONTENT
        assert calls == [('git', 'StarRailCopilot', None)]


class TestLogBarrier:
    """The url of the barrier of a workspace, by the barrier it holds."""

    def test_a_pack_workspace(self, fs, run_dir):
        """The pack server switches the version at packrepo/latest.pack."""
        folder = workspace_of(run_dir, 'Author_Repo_master')
        fs.create_dir(folder.joinpath('packrepo'))
        fs.create_file(folder.joinpath('packrepo').joinpath('latest.pack'), contents=b'c3')
        with logger.mock_capture_writer() as capture:
            main_module.log_barrier(folder, 'Author_Repo_master', '127.0.0.1:8000', '/pack')
        assert capture.concat() == """\
INFO | http://127.0.0.1:8000/pack/Author_Repo_master/packrepo/latest.pack
"""

    def test_a_git_workspace(self, fs, run_dir):
        """The git-over-cdn server switches the version at latest.json."""
        folder = workspace_of(run_dir, 'Author_Repo_master')
        fs.create_dir(folder)
        fs.create_file(folder.joinpath('latest.json'), contents='{}')
        with logger.mock_capture_writer() as capture:
            main_module.log_barrier(folder, 'Author_Repo_master', '127.0.0.1:8000', '/pack')
        assert capture.concat() == """\
INFO | http://127.0.0.1:8000/pack/Author_Repo_master/latest.json
"""

    def test_a_workspace_of_both_barriers(self, fs, run_dir):
        """The two barriers are logged, the folder is served as it is."""
        folder = workspace_of(run_dir, 'Author_Repo_master')
        fs.create_dir(folder.joinpath('packrepo'))
        fs.create_file(folder.joinpath('packrepo').joinpath('latest.pack'), contents=b'c3')
        fs.create_file(folder.joinpath('latest.json'), contents='{}')
        with logger.mock_capture_writer() as capture:
            main_module.log_barrier(folder, 'Author_Repo_master', '127.0.0.1:8000', '/pack')
        assert capture.concat() == """\
INFO | http://127.0.0.1:8000/pack/Author_Repo_master/packrepo/latest.pack
INFO | http://127.0.0.1:8000/pack/Author_Repo_master/latest.json
"""

    def test_a_workspace_without_a_barrier(self, fs, run_dir):
        """A workspace a run has not published yet is reported, not skipped silently."""
        folder = workspace_of(run_dir, 'Author_Repo_master')
        fs.create_dir(folder)
        with logger.mock_capture_writer() as capture:
            main_module.log_barrier(folder, 'Author_Repo_master', '127.0.0.1:8000', '/pack')
        assert capture.concat() == f"""\
WARNING | No barrier in "{folder}" yet, the workspace is served as it is
"""


@pytest.fixture
def root(fs, monkeypatch):
    """
    A run directory of the fake filesystem, and a real run-directory check.

    Returns:
        PathStr: Absolute path of the run directory
    """
    root = PathStr.new(fs.root_dir.path).joinpath('deploy')
    root.makedirs(exist_ok=True)
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)
    # the undecorated check: the decorator keeps the first result of the
    # process, and every test of this file needs its own
    monkeypatch.setattr(main_module, 'check_run_dir', check_run_dir.__wrapped__)
    original_traceback_locals = logger.show_traceback_locals
    yield root
    # main() mutes traceback locals for the process: restore the default
    logger.mute_traceback_locals(not original_traceback_locals)


def run_cli(monkeypatch, argv):
    """
    Run `main()` with these arguments.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        argv (list[str]): Arguments, without the program name

    Returns:
        int: The exit code, None when main() returned normally
    """
    monkeypatch.setattr(sys, 'argv', ['main'] + argv)
    try:
        main_module.main()
    except SystemExit as e:
        return e.code
    return None


def stub_server(monkeypatch, error=None, calls=None):
    """
    Replace the entry with one that returns or raises.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        error (Exception): Raised by the run, None to return
        calls (list): Filled with the arguments of every call
    """
    calls = [] if calls is None else calls

    class FakeServer:
        async def run(self, files=None, steps=None):
            calls.append(('run', files, steps))
            if error is not None:
                raise error

        async def serve(self, host='127.0.0.1', port=8000):
            calls.append(('serve', host, port))

    monkeypatch.setattr(main_module, 'DeployServer', FakeServer)
    return calls


class TestSingleEntry:
    """One command line for the whole run directory, and no second one."""

    def test_the_runs_have_no_entry(self):
        """The two run classes are libraries, not commands."""
        import alasio.deploy_dev.git_over_cdn.run as git_run
        import alasio.deploy_dev.pack_server.run as pack_run

        for module in (git_run, pack_run):
            assert not hasattr(module, 'main'), module.__name__

    def test_the_runs_list_no_folder(self):
        """Only the entry enumerates the config folder: a run takes one config.

        A run that listed the folder itself would be a second place that
        decides what runs and a second place that has to agree on the Type
        filter.
        """
        from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun
        from alasio.deploy_dev.pack_server.run import PackRun

        for run_class in (PackRun, GitOverCdnRun):
            assert not hasattr(run_class, 'iter_config'), run_class.__name__
            assert not hasattr(run_class, 'run'), run_class.__name__
            # one method run_config(), and the cached repo property
            assert sorted(
                name for name in vars(run_class)
                if not name.startswith('_')) == ['repo', 'run_config'], run_class.__name__

    def test_no_server_class_is_left(self):
        """Each server is one run class: the ...Server classes are gone."""
        for name in (
                'alasio.deploy_dev.pack_server.run',
                'alasio.deploy_dev.git_over_cdn.run'):
            module = importlib.import_module(name)
            for value in vars(module).values():
                class_name = getattr(value, '__name__', '')
                assert not class_name.endswith('Server'), (name, class_name)

    def test_the_serving_step_is_in_the_entry(self):
        """The app and the folder of the serving step live in the entry, no module of its own.

        A module of its own would be a second place that decides which folder
        is served and under which url; the entry is the one `main()`.
        """
        assert main_module.create_serve_app.__module__ == 'alasio.deploy_dev.main'
        assert main_module.pack_folder.__module__ == 'alasio.deploy_dev.main'
        assert main_module.PACK_URL == f'/{main_module.PACK_FOLDER}'

    @pytest.mark.parametrize('name', [
        'alasio.deploy_dev.pack_server.main',
        'alasio.deploy_dev.pack_server.serve',
        'alasio.deploy_dev.serve',
        'alasio.deploy_dev.git_over_cdn.main',
        'alasio.deploy_dev.git_over_cdn.server',
    ])
    def test_the_old_entries_are_gone(self, name):
        """A module that was an entry is not importable any more, so `-m` fails loudly."""
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)

    def test_the_common_entry(self):
        """The one entry is a module of the run directory, and it runs both commands."""
        parser = main_module.build_parser()
        assert main_module.main.__module__ == 'alasio.deploy_dev.main'
        # the two commands of the entry, and no more
        for command in ('run', 'serve'):
            assert parser.parse_args([command]).command == command
        assert parser.parse_args([]).command == 'run'

    def test_the_runs_the_entry_dispatches_to(self):
        """The entry runs each Type by the registry, not by an import of an entry."""
        from alasio.deploy_dev.git_over_cdn.run import GitOverCdnRun
        from alasio.deploy_dev.pack_server.run import PackRun

        assert main_module.SERVERS[PackRepoConfig.TYPE] == (PackRepoConfig, PackRun)
        assert main_module.SERVERS[GitOverCdnConfig.TYPE] == (GitOverCdnConfig, GitOverCdnRun)


class TestCliRoot:
    """The run directory is checked before the first log line."""

    def test_a_missing_root_is_a_usage_error(self, root, monkeypatch):
        """A mistyped root is refused and nothing is created on the disk."""
        missing = PathStr.new(root).joinpath('typo')
        stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--root', str(missing)]) == 2
        assert not missing.exists()

    def test_the_library_is_refused(self, root, monkeypatch):
        """The library itself is not a run directory."""
        stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--root', str(env.ALASIO_ROOT)]) == 2

    def test_a_run_directory_is_accepted(self, root, monkeypatch):
        """A usable root reaches the run of the configs."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--root', str(root)]) is None
        assert capture.concat() == START_LOG
        assert calls == [('run', None, RunSteps())]

    def test_the_root_is_set_before_the_first_log(self, root, monkeypatch):
        """--root is set before the first log: the log file of the process is
        decided by the first write, see LogWriter.file."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--root', str(root)]) is None
        assert calls == [('run', None, RunSteps())]
        # the first line of the log is the start header of the run, written
        # after env.PROJECT_ROOT was set
        assert 'INFO | START' in capture.concat()


class TestCliExitCode:
    """The code tells a fixable config from a run worth retrying."""

    def test_a_successful_run_exits_zero(self, root, monkeypatch):
        """Every config published: 0."""
        stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, []) is None
        assert capture.concat() == START_LOG

    def test_a_config_error_exits_two(self, root, monkeypatch):
        """A value the operator has to edit: 2."""
        stub_server(monkeypatch, error=ConfigError('Empty Author'))
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, []) == 2
        assert capture.concat() == START_LOG + 'ERROR | ConfigError: Empty Author\n'

    def test_a_retryable_failure_exits_one(self, root, monkeypatch):
        """A failure a later run may not see: 1."""
        stub_server(monkeypatch, error=RunError([('a.yaml', 'connection reset')]))
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, []) == 1
        assert capture.concat() == START_LOG + 'ERROR | RunError: Failed to run 1 config: a.yaml\n'

    def test_a_root_that_vanished_exits_two(self, root, monkeypatch):
        """A root that stops being usable during the run is not a retry."""
        stub_server(monkeypatch, error=RunDirError('Run directory was removed'))
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, []) == 2
        assert capture.concat() == START_LOG + 'ERROR | RunDirError: Run directory was removed\n'


class TestCliTracebackLocals:
    """Deploy logs may be published: exception tracebacks leave locals out."""

    def test_a_failed_config_hides_traceback_locals(self, root, monkeypatch):
        """A failure logged by the run does not print the locals of its frames."""
        secret = 'DUMMY_COS_SECRET_KEY_ABCDEFGHIJKLMNOP'
        make_pack(root)
        use_memory_lock(monkeypatch)

        class FailingRun:
            def __init__(self, config, client=None):
                self.config = config

            async def run_config(self, steps=None):
                secret_key = secret
                raise RuntimeError('network down')

        monkeypatch.setitem(main_module.SERVERS, 'pack', (PackRepoConfig, FailingRun))
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, []) == 1
        assert capture.fd.any_contains('RuntimeError: network down')
        assert not capture.fd.any_contains(secret)
        assert not capture.backend.any_contains(secret)


class TestConfigFilename:
    """The value of --config, resolved to a file name of the config folder."""

    @pytest.mark.parametrize('name, expected', [
        # the name of the folder, with and without the suffix of a config file
        ('alas_master', 'alas_master.yaml'),
        ('alas_master.yaml', 'alas_master.yaml'),
        ('alas_master.YAML', 'alas_master.YAML'),
        # another suffix is kept as written, the folder reports the name
        ('alas_master.yml', 'alas_master.yml'),
        # a dot of the name itself is not a suffix of a config file
        ('alas.master', 'alas.master.yaml'),
    ])
    def test_the_name(self, name, expected):
        """A name without the suffix gets it, a name with one keeps its own."""
        assert main_module.config_filename(name) == expected


class TestCliArguments:
    """The arguments of the two commands."""

    def test_the_dry_run_reaches_the_run(self, root, monkeypatch):
        """--dry-run names the step it plans."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--dry-run=generate']) is None
        assert capture.concat() == START_LOG
        assert calls == [('run', None, RunSteps(dry_run=STEP_GENERATE))]

    def test_the_dry_run_of_the_other_step(self, root, monkeypatch):
        """The upload is the other step a plan may name."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--dry-run=upload']) is None
        assert capture.concat() == START_LOG
        assert calls == [('run', None, RunSteps(dry_run=STEP_UPLOAD))]

    def test_a_dry_run_without_a_step(self, root, monkeypatch):
        """There is no plan of the whole flow: the two steps read different worlds."""
        calls = stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--dry-run']) == 2
        assert run_cli(monkeypatch, ['--dry-run=all']) == 2
        assert calls == []

    def test_the_action_of_one_step(self, root, monkeypatch):
        """--action runs the step it names, and only that one."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--action=generate']) is None
            assert calls == [('run', None, RunSteps(action=STEP_GENERATE))]
            calls.clear()
            assert run_cli(monkeypatch, ['--action=upload']) is None
        assert capture.concat() == START_LOG * 2

    def test_an_action_and_a_dry_run_are_exclusive(self, root, monkeypatch):
        """One run either runs a step or plans one, never both."""
        calls = stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--action=generate', '--dry-run']) == 2
        assert run_cli(monkeypatch, ['--action=upload', '--dry-run=upload']) == 2
        assert calls == []

    def test_an_unknown_action_or_dry_run(self, root, monkeypatch):
        """A value outside the steps is a usage error."""
        stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--action=publish']) == 2
        assert run_cli(monkeypatch, ['--dry-run=publish']) == 2

    def test_the_run_command(self, root, monkeypatch):
        """run is the default command, and it can be named."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['run']) is None
        assert capture.concat() == START_LOG
        assert calls == [('run', None, RunSteps())]

    def test_the_config_of_the_run(self, root, monkeypatch):
        """--config names one config, by the name the config folder shows."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--config', 'alas_master']) is None
        assert capture.concat() == START_LOG
        assert calls == [('run', ['alas_master.yaml'], RunSteps())]

    def test_the_config_with_its_suffix(self, root, monkeypatch):
        """The suffix of the file may be written out."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--config', 'alas_master.yaml']) is None
        assert capture.concat() == START_LOG
        assert calls == [('run', ['alas_master.yaml'], RunSteps())]

    def test_the_config_of_serve(self, root, monkeypatch):
        """serve serves the whole pack folder, it has no config of its own."""
        calls = stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['serve', '--config', 'alas_master']) == 2
        assert calls == []

    def test_a_name_that_is_not_a_config(self, root, monkeypatch):
        """A name the config folder does not hold is a configuration error."""
        make_pack(root, name='other.yaml', repo='Alasio')
        calls = []
        use_servers(monkeypatch, calls)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['--config', 'alas_master']) == 2
        assert calls == []
        assert 'No config named "alas_master.yaml"' in capture.concat()

    def test_the_serve_command(self, root, monkeypatch):
        """serve binds the host and the port of the command line."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['serve', '--host', '0.0.0.0', '--port', '8123']) is None
        assert capture.concat() == START_LOG
        assert calls == [('serve', '0.0.0.0', 8123)]

    def test_the_serve_defaults(self, root, monkeypatch):
        """serve binds the loopback address and port 8000 by default."""
        calls = stub_server(monkeypatch)
        with logger.mock_capture_writer() as capture:
            assert run_cli(monkeypatch, ['serve']) is None
        assert capture.concat() == START_LOG
        assert calls == [('serve', '127.0.0.1', 8000)]

    def test_an_unknown_argument(self, root, monkeypatch):
        """An argument that is not known is a usage error."""
        stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--nope']) == 2

    def test_the_arguments_of_the_other_command(self, root, monkeypatch):
        """--port is not an argument of run, --dry-run and --action are not of serve."""
        stub_server(monkeypatch)
        assert run_cli(monkeypatch, ['--port', '8000']) == 2
        assert run_cli(monkeypatch, ['serve', '--dry-run']) == 2
        assert run_cli(monkeypatch, ['serve', '--action=upload']) == 2
