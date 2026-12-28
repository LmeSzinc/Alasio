"""
Tests for PackRun: one config is generated and then published, in that order.

The generation (PackRepo / Repo) is faked on the run module, the config reader is
real and the publication runs over the in-process COS and 123pan WebDAV services,
so the tests check the chain itself: a config that fails to generate is not
published, a failed publication is reported, and the two halves see the same
config object.

`run_config()` takes a config object that the caller read and runs under a lock
the caller holds: the entry of the run directory lists the folder, reads each
file and takes the lock, so the order of the configs, the per-config log files
and the lock are tested there.

The matrix of `--action` / `--dry-run` (TestTheFiveRuns) and TestWebDavWholeRun
assert whole logs: the generation is the flow of Repo over the mock repo and the
publication is the real one over the in-process services. The first publication
to the fake 123pan service transfers one at a time; the reruns gate the fake
service to fix the order of the concurrent proof results and assert the
two-sided proof, its fallback and its breaker. The other tests stub the steps,
because what they decide is not what a step logs.
"""

import re
from types import SimpleNamespace

import pytest
import trio

import alasio.deploy_dev.pack_server.publish.upload as upload_module
import alasio.deploy_dev.pack_server.run as run_module
from alasio.codegen.pypisite.flat.gen import STYLE_FILE
from alasio.deploy_dev.pack_server.model import (
    STEP_GENERATE, STEP_UPLOAD, ConfigError, PackRepoConfig, PackRepoModel, RepoConfig, RunSteps, WebDavRemote
)
from alasio.deploy_dev.pack_server.publish.channel import ChannelUpload
from alasio.deploy_dev.pack_server.repo import Repo
from alasio.deploy_dev.pack_server.repo_latest import LATEST_FILE, RepoLatest
from alasio.deploy_dev.pack_server.run import PackRun
from alasio.ext import env
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import BUILTIN_GITATTRIBUTES, PAGE_SHEET, use_memory_lock
from tests.deploy_dev.pack_server.publish import conftest as publish_fixtures
from tests.deploy_dev.pack_server.publish.conftest import (
    AUTHOR, BRANCH, BROKEN_VALUE_CONFIG, CHANNEL, ENV_PREFIX, REPO, Generation, make_model, make_remote,
    write_text_config
)
from tests.deploy_dev.pack_server.test_repo import make_repo, register_wheels
from tests.deploy_dev.store.pan123webdav.fake_pan123webdav import FakePan123WebDav

# the fixtures of the publication, reused here: the services of the mirror and the
# credentials belong to that package, and the run drives the real publication
credentials_env = publish_fixtures.credentials_env
fake_cos = publish_fixtures.fake_cos

pytestmark = [
    pytest.mark.parallel,
]

FILE = 'LmeSzinc_Repo_master.yaml'


@pytest.fixture
def run_dir(fs, monkeypatch):
    """
    A run directory of the pack server, set as env.PROJECT_ROOT.

    The lock of a channel is swapped for the in-memory lock of the tests, see
    the conftest of the pack server. The builtin .gitattributes of the library
    and the css sheet of the flat page are next to the run directory, the way
    the conftest of the pack server provides them: the tests of the whole flow
    run the pack encoders over the mock repo.

    Returns:
        PathStr: Absolute path of the run directory
    """
    root = PathStr.new(fs.root_dir.path)
    library = root.joinpath('alasio')
    run = root.joinpath('pack_server')
    fs.create_dir(library)
    run.makedirs(exist_ok=True)
    fs.create_file(library.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
    fs.create_file(STYLE_FILE, contents=PAGE_SHEET)
    monkeypatch.setattr(env, 'ALASIO_ROOT', library)
    monkeypatch.setattr(env, 'PROJECT_ROOT', run)
    use_memory_lock(monkeypatch)
    return run


def write_config(root, name=FILE, remotes=None, branch=BRANCH):
    """
    Write a config file of a run directory.

    Args:
        root (PathStr): Run directory
        name (str): File name in the config folder. Defaults to FILE
        remotes (dict): The remotes of the config, one fake COS by default
        branch (str): Branch of the repo, the last part of the workspace name.
            Defaults to BRANCH
    """
    folder = root.joinpath('config')
    folder.makedirs(exist_ok=True)
    model = make_model(remotes)
    model.Repo.Branch = branch
    path = folder.joinpath(name)
    with logger.mock_capture_writer() as capture:
        YamlConfig(path, model=PackRepoModel).write_data(model)
    assert capture.concat() == f"""\
INFO | Write config {path}
"""


def read_config(root, name=FILE):
    """
    Read the config file of the test the way the entry does.

    Args:
        root (PathStr): Run directory
        name (str): File name in the config folder. Defaults to FILE

    Returns:
        PackRepoConfig: The reader of the file
    """
    return PackRepoConfig(name)


def stub_generation(monkeypatch, calls=None, fail=()):
    """
    Replace the two steps of a generation with ones that record the call.

    The generate step writes a generation on the disk, so the upload that
    follows it finds a workspace; the plan step only records the call.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        calls (list): ('generate' | 'plan', workspace name) of every call,
            filled here
        fail (tuple): Config names whose generation fails
    """
    calls = [] if calls is None else calls

    def generate(self):
        name = self.config.data.workspace_name
        if name in fail:
            raise ValueError(f'cannot pack {name}')
        # the generator writes pack/{workspace}; the name of the fixture channel
        # is the one of make_model()
        folder = env.PROJECT_ROOT.joinpath('pack').joinpath(name)
        generation = Generation(folder)
        generation.write('aaaaaaaa', {
            'packrepo/aaaaaaaa/full.pack': b'full pack',
        })
        calls.append(('generate', name))
        # the record of the generation, read back from the barrier the stub just
        # wrote: the flow answers the record of the file, not a summary of it
        return SimpleNamespace(latest=RepoLatest(generation.path(f'packrepo/{LATEST_FILE}')))

    def plan(self):
        calls.append(('plan', self.config.data.workspace_name))
        return {'latest': '', 'window': 0, 'present': 0, 'barrier': ''}

    monkeypatch.setattr(PackRun, '_generate', generate)
    monkeypatch.setattr(PackRun, '_plan', plan)
    return calls


class TestTheClone:
    """The clone is built from the config reader, whose file names its folder."""

    def test_the_config_reader_reaches_the_clone(self, run_dir, monkeypatch):
        """The generation hands the reader to the clone of its repo, once per run."""
        write_config(run_dir)
        seen = []
        repo = object()

        class FakePackRepo:
            def __init__(self, config):
                seen.append(config)

            def run(self):
                return repo

        class FakeRepo:
            def __init__(self, repo, config):
                pass

            def run(self):
                pass

            def plan(self):
                return {}

            def commit(self):
                pass

        monkeypatch.setattr(run_module, 'PackRepo', FakePackRepo)
        monkeypatch.setattr(run_module, 'Repo', FakeRepo)
        config = read_config(run_dir)
        runner = PackRun(config)
        runner._generate()
        runner._plan()
        assert seen == [config]
        assert runner.repo is repo

    def test_the_repo_cache_is_used_when_set(self, run_dir, monkeypatch):
        """A repo set on the run, the way CI sets its checkout, skips the clone."""
        write_config(run_dir)
        repo = object()
        seen = []

        class FakePackRepo:
            def __init__(self, config):
                raise AssertionError('PackRepo must not be built when repo is set')

        class FakeRepo:
            def __init__(self, repo, config):
                seen.append(repo)

            def run(self):
                pass

            def plan(self):
                return {}

            def commit(self):
                pass

        monkeypatch.setattr(run_module, 'PackRepo', FakePackRepo)
        monkeypatch.setattr(run_module, 'Repo', FakeRepo)
        config = read_config(run_dir)
        runner = PackRun(config)
        runner.repo = repo
        runner._generate()
        runner._plan()
        assert seen == [repo, repo]


class TestPackRun:
    """Generate then publish, for the one config the caller read, and the upload alone."""

    @pytest.mark.trio
    async def test_the_two_halves_see_the_config_object(self, run_dir, credentials_env,
                                                       monkeypatch):
        """The generation and the publication read the object the caller read.

        One file, one read: the caller's reader is what both halves use, so an
        edit of the file between the read and the run does not reach the run.
        """
        write_config(run_dir)
        stub_generation(monkeypatch)
        seen = []
        generate = PackRun._generate

        def checked_generate(self):
            seen.append(self.config)
            return generate(self)

        original = ChannelUpload.run

        async def checked_upload(self, dry_run=False):
            seen.append(self.local.workspace)
            return await original(self, dry_run)

        monkeypatch.setattr(PackRun, '_generate', checked_generate)
        monkeypatch.setattr(ChannelUpload, 'run', checked_upload)
        publish_fixtures.prewarm_upload_runs(monkeypatch)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await PackRun(config, client=credentials_env.client()).run_config()
        assert capture.concat() == f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is done, version=aaaaaaaa
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/3        9.00B packrepo/aaaaaaaa/full.pack
INFO | [cos-main] {CHANNEL}: version=aaaaaaaa 3 to upload (284.00B), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT     2/3       28.00B packrepo/latest.pack  barrier
INFO |   PUT     3/3      247.00B manifest.json  manifest
"""
        # the generation gets the object, the publication the folder of the same
        # workspace: one file, one read
        assert seen[0] is config
        assert seen[1] == env.PROJECT_ROOT.joinpath('pack').joinpath(
            config.data.workspace_name)

    @pytest.mark.trio
    async def test_a_failed_generation_is_not_published(self, run_dir, credentials_env,
                                                        monkeypatch):
        """A config whose generation failed is reported and its mirror untouched."""
        write_config(run_dir)
        stub_generation(monkeypatch, fail=(CHANNEL,))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ValueError, match=f'cannot pack {CHANNEL}'):
                await PackRun(read_config(run_dir), client=credentials_env.client()).run_config()
        assert capture.concat() == """\
============================================= GENERATE =============================================
INFO | GENERATE
"""
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_a_value_that_fell_back_is_refused(self, run_dir, credentials_env):
        """A value the reader replaced with its default stops the config.

        YamlConfig falls back to the default of a value that fails validation
        and records the failure; the run must not publish with a value nobody
        wrote, so require_valid() refuses the file before the first request.
        """
        path = run_dir.joinpath('config').joinpath(FILE)
        write_text_config(run_dir, BROKEN_VALUE_CONFIG, FILE)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(ConfigError, match='Concurrency'):
                await PackRun(read_config(run_dir), client=credentials_env.client()).run_config()
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: ErrorInfoDetail(msg='Expected `int`, got `str` - at `$.Publish[...].Concurrency`', type=<ErrorType.TYPE_MISMATCH>, loc=('Publish', 'cos-main', 'Concurrency'), ctx=ErrorCtx(expected='int', got='str'), error_value=UNSET, loc_resolved=True, error_value_resolved=False), file={path}
INFO | Write config {path}
"""
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_a_broken_config_is_refused(self, run_dir, credentials_env, monkeypatch):
        """A config that has to be edited fails before the generation.

        It is a ConfigError, not a failed config: another attempt cannot fix a
        value the operator has to fill in.
        """
        folder = run_dir.joinpath('config')
        folder.makedirs(exist_ok=True)
        with logger.mock_capture_writer() as capture:
            YamlConfig(folder.joinpath(FILE), model=PackRepoModel).write_data(
                PackRepoModel(Repo=RepoConfig(Remote='u', Author='', Repo=REPO, Branch=BRANCH)))
        assert capture.concat() == f"""\
INFO | Write config {folder.joinpath(FILE)}
"""
        generated = stub_generation(monkeypatch)
        # the reader refuses the empty Author, before a run is built
        with pytest.raises(ConfigError, match='Empty Author'):
            read_config(run_dir)
        assert generated == []
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_config_of_another_server_is_refused(self, run_dir, credentials_env):
        """A git config never reaches the pack reader, and its mirror is untouched."""
        folder = run_dir.joinpath('config')
        folder.makedirs(exist_ok=True)
        with open(folder.joinpath(FILE), 'w', encoding='utf-8') as f:
            f.write(f"""\
Type: git
Repo:
  Remote: https://github.com/LmeSzinc/{REPO}
  Author: {AUTHOR}
  Repo: {REPO}
  Branch: {BRANCH}
""")
        with pytest.raises(ConfigError, match='declares Type "git"'):
            read_config(run_dir)
        assert credentials_env.objects == {}

    @pytest.mark.trio
    @pytest.mark.parametrize('remotes', [
        {},
        {'cos-main': make_remote(Concurrency=1)},
    ])
    @pytest.mark.parametrize('steps', [
        RunSteps(action=STEP_UPLOAD),
        RunSteps(dry_run=STEP_UPLOAD),
    ])
    @pytest.mark.parametrize('credentials', [False, True])
    @pytest.mark.parametrize('workspace_exists', [False, True])
    async def test_an_upload_without_a_barrier_is_skipped(
            self, run_dir, fake_cos, monkeypatch, remotes, steps, credentials, workspace_exists):
        """An upload of a workspace with no barrier logs a warning and returns None.

        The step has nothing to publish until a generation writes the barrier:
        the skip happens before the store is created, so missing credentials
        are not a configuration error and no request is sent, even when the
        config publishes nowhere.
        """
        if credentials:
            monkeypatch.setenv(f'{ENV_PREFIX}_SECRET_ID', fake_cos.secret_id)
            monkeypatch.setenv(f'{ENV_PREFIX}_SECRET_KEY', fake_cos.secret_key)
        else:
            monkeypatch.delenv(f'{ENV_PREFIX}_SECRET_ID', raising=False)
            monkeypatch.delenv(f'{ENV_PREFIX}_SECRET_KEY', raising=False)
        write_config(run_dir, remotes=remotes)
        if workspace_exists:
            workspace_of().makedirs(exist_ok=True)
        config = read_config(run_dir)
        created = []

        def fail_create_store(*args, **kwargs):
            created.append((args, kwargs))
            raise AssertionError('create_store must not be called without a barrier')

        monkeypatch.setattr(upload_module, 'create_store', fail_create_store)
        with logger.mock_capture_writer() as capture:
            result = await PackRun(config, client=fake_cos.client()).run_config(steps=steps)
        assert result is None
        assert created == []
        assert fake_cos.requests == []
        expected = f'INFO | Config "{config.file}": the generation is skipped\n'
        if steps.plans(STEP_UPLOAD):
            expected += (
                f'INFO | Config "{config.file}": the upload is planned, nothing is written\n')
        expected += (
            f'WARNING | Config "{config.file}": the workspace holds no barrier, '
            f'the upload is skipped\n')
        assert capture.concat() == expected


# one transfer in flight, so the lines of a publication come in the order of the
# manifest, which is what the log of a run is asserted against
ONE_AT_A_TIME = {'cos-main': make_remote(Concurrency=1)}

# the version the mock repo of the tests packs, the newest commit of make_repo()
VERSION = 'c3'


def workspace_of():
    """
    The workspace of the config of the tests: {run directory}/pack/{channel}

    Returns:
        PathStr: Absolute path of the folder
    """
    return env.PROJECT_ROOT.joinpath('pack').joinpath(CHANNEL)


def real_generation(monkeypatch, mirror):
    """
    Replace the clone with the mock repo, and keep both steps of it real.

    The clone is the one step a test cannot run, it reaches the network: the
    generation of the config is then the flow of Repo, and its plan is the plan
    of the same flow, so the log of a run is the log of the real thing.

    Args:
        monkeypatch (pytest.MonkeyPatch): The fixture of the test
        mirror (MockMirror): The mirror the wheels of the flow are fetched from
    """

    def generate(self):
        gen = Repo(make_repo(), self.config.data, client=mirror.client)
        gen.run()
        gen.commit()
        return gen

    def plan(self):
        return Repo(make_repo(), self.config.data, client=mirror.client).plan()

    monkeypatch.setattr(PackRun, '_generate', generate)
    monkeypatch.setattr(PackRun, '_plan', plan)
    # most tests of this file assert the log of a run: the local generation is
    # warmed in prepare(), so the completion line stays out of the capture
    publish_fixtures.prewarm_upload_runs(monkeypatch)


def generate_workspace(config, mirror):
    """
    Write the generation of the config before the call under test.

    Args:
        config (PackRepoConfig): The config of the repo
        mirror (MockMirror): The mirror the wheels are fetched from

    Returns:
        Repo: The flow that ran
    """
    gen = Repo(make_repo(), config.data, client=mirror.client)
    gen.run()
    gen.commit()
    return gen


def generation_log(config, workspace):
    """
    The log of one generation, the whole flow of Repo.

    Args:
        config (PackRepoConfig): The config the run read
        workspace (PathStr): Folder of the workspace

    Returns:
        str: The log, one line per file the flow writes
    """
    return f"""\
============================================= GENERATE =============================================
INFO | GENERATE
---------------------------------------------- WHEELS ----------------------------------------------
INFO | WHEELS
INFO | Using pack_deps of module/config/_index/mod_entry.yaml at c3: httpx, alasio
INFO | Published 2 pins of "{CHANNEL}": demo==1.0, msgspec==0.22.0
INFO | [1/2] Fetching wheels of "demo==1.0", index="http://mirror"
INFO | Download index page: "http://mirror/demo/"
INFO | Download wheel: "http://mirror/packages/demo-1.0-py3-none-any.whl" -> "{workspace}/.wheel_cache/demo/1.0/demo-1.0-py3-none-any.whl"
INFO | [2/2] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-py3-none-any.whl" -> "{workspace}/.wheel_cache/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl"
INFO | [1/2] Publishing wheels of "demo==1.0"
INFO | Copy wheel: "{workspace}/.wheel_cache/demo/1.0/demo-1.0-py3-none-any.whl" -> "{workspace}/wheel/demo/1.0/demo-1.0-py3-none-any.whl"
INFO | [2/2] Publishing wheels of "msgspec==0.22.0"
INFO | Copy wheel: "{workspace}/.wheel_cache/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl" -> "{workspace}/wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl"
----------------------------------------- DEPENDENCY PACKS -----------------------------------------
INFO | DEPENDENCY PACKS
INFO | [1/2] Fetching wheel of "httpx==0.28.1", index="http://mirror", role=target
INFO | Download index page: "http://mirror/httpx/"
INFO | Download wheel: "http://mirror/packages/httpx-0.28.1-py3-none-any.whl" -> "{workspace}/.wheel_cache/httpx/0.28.1/httpx-0.28.1-py3-none-any.whl"
INFO | [2/2] Fetching wheel of "alasio==2.0.3", index="http://mirror", role=target
INFO | Download index page: "http://mirror/alasio/"
INFO | Download wheel: "http://mirror/packages/alasio-2.0.3-py3-none-any.whl" -> "{workspace}/.wheel_cache/alasio/2.0.3/alasio-2.0.3-py3-none-any.whl"
INFO | Generating the dependency packs of "{CHANNEL}": 2 dependencies, 2 versions
INFO | [1/2] Building dependency packs of "httpx": 1 versions, target=0.28.1
INFO | Writing full pack: "{workspace}/packdep/httpx/0.28.1/full.pack"
INFO | [2/2] Building dependency packs of "alasio": 1 versions, target=2.0.3
INFO | Writing full pack: "{workspace}/packdep/alasio/2.0.3/full.pack"
INFO | Dependency packs of "{CHANNEL}" generated
---------------------------------------------- PACKS -----------------------------------------------
INFO | PACKS
INFO | Generating packs of "{CHANNEL}": 1 versions, latest={VERSION}
INFO | Writing full pack: "{workspace}/packrepo/{VERSION}/full.pack"
INFO | Packs of "{CHANNEL}" generated, latest={VERSION}
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Exporting the release trees of "{CHANNEL}": version={VERSION}
INFO | Unpacking the tree of {VERSION} to "{workspace}/.repo"
INFO | Unpacking data to "{workspace}/.repo"
INFO | Replacing files to "{workspace}/.repo"
INFO | Unpack done
INFO | Touched 6 release files of "{workspace}/.repo"
INFO | Unpacking 2 dependencies of "{CHANNEL}" to "{workspace}/.dep"
INFO | [1/2] Unpacking "httpx==0.28.1" to "{workspace}/.dep"
INFO | Unpacking data to "{workspace}/.dep", name="httpx"
INFO | Replacing files to "{workspace}/.dep", name="httpx"
INFO | Unpack done
INFO | Touched 9 release files of "{workspace}/.dep"
INFO | [2/2] Unpacking "alasio==2.0.3" to "{workspace}/.dep"
INFO | Unpacking data to "{workspace}/.dep", name="alasio"
INFO | Replacing files to "{workspace}/.dep", name="alasio"
INFO | Unpack done
INFO | Touched 8 release files of "{workspace}/.dep"
INFO | Copy deploy config: "{workspace}/.repo/config/deploy.template.yaml" -> "{workspace}/.repo/config/deploy.yaml"
INFO | Copy app asar: "{workspace}/.dep/alasio/deploy_data/webapp/app.asar" -> "{workspace}/.repo/resources/app.asar"
-------------------------------------------- PIP INDEX ---------------------------------------------
INFO | PIP INDEX
INFO | Publishing the pip index pages of "{CHANNEL}": demo, msgspec
INFO | Write page: "{workspace}/wheel/demo/index.html"
INFO | Write page: "{workspace}/wheel/msgspec/index.html"
INFO | Write page: "{workspace}/wheel/index.html"
INFO | Write page: "{workspace}/wheel/flat.html"
------------------------------------------- LATEST PACK --------------------------------------------
INFO | LATEST PACK
INFO | Writing latest info: version={VERSION}, "{workspace}/packrepo/latest.pack"
--------------------------------------------- MANIFEST ---------------------------------------------
INFO | MANIFEST
INFO | Manifest of "{CHANNEL}": version={VERSION}, 10 files, 33 private
INFO | Write local manifest: "{workspace}/.manifest.json"
INFO | Write manifest: "{workspace}/manifest.json"
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO | Cleaned up "{CHANNEL}": 45 files kept, 0 removed
INFO | Repo "{CHANNEL}" committed
INFO | Config "{config.file}": the generation is done, version={VERSION}
"""


def generated_workspace_log(config, workspace):
    """
    The log of generate_workspace(), the Repo flow without the PackRun wrapper.

    Args:
        config (PackRepoConfig): The config the run read
        workspace (PathStr): Folder of the workspace

    Returns:
        str: The log, one line per file the flow writes
    """
    lines = generation_log(config, workspace).splitlines()
    return "\n".join(lines[2:-1]) + "\n"


def generation_plan_log(config, workspace):
    """
    The log of one plan of a generation, the whole plan of Repo.

    Args:
        config (PackRepoConfig): The config the run read
        workspace (PathStr): Folder of the workspace

    Returns:
        str: The log, one line per pack the plan names
    """
    return f"""\
============================================= GENERATE =============================================
INFO | GENERATE
INFO | Config "{config.file}": the generation is planned, nothing is written
-------------------------------------------- WORKSPACE ---------------------------------------------
INFO | WORKSPACE
INFO | Barrier of the workspace: none, the run publishes the first version
---------------------------------------------- WHEELS ----------------------------------------------
INFO | WHEELS
INFO | Wheels not planned: the pins are fetched while the run goes, and a plan that named them would download them or guess
----------------------------------------- DEPENDENCY PACKS -----------------------------------------
INFO | DEPENDENCY PACKS
INFO | Using pack_deps of module/config/_index/mod_entry.yaml at c3: httpx, alasio
INFO | Plan of the dependency packs of "{CHANNEL}": 2 dependencies, 2 versions
INFO | [1/2] Dependency packs of "httpx": 1 versions, target=0.28.1
INFO | Would write full pack: "{workspace}/packdep/httpx/0.28.1/full.pack"
INFO | [2/2] Dependency packs of "alasio": 1 versions, target=2.0.3
INFO | Would write full pack: "{workspace}/packdep/alasio/2.0.3/full.pack"
INFO | Plan of the dependency packs of "{CHANNEL}": 0 kept, 2 to write
---------------------------------------------- PACKS -----------------------------------------------
INFO | PACKS
INFO | Plan of the packs of "{CHANNEL}": 1 versions, latest={VERSION}
INFO | The dependency snapshot is not final, the channels httpx, alasio have no target full pack on the disk: every pack of the version is planned as written
INFO | Would write full pack: "{workspace}/packrepo/{VERSION}/full.pack"
INFO | Plan of the packs of "{CHANNEL}": 0 kept, 1 to write
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Release trees not planned: they are unpacked from the wheels the run fetches, and a plan that named them would download them or guess
"""


def upload_log():
    """
    The log of one publication, the real flow over the fake COS service.

    Returns:
        str: The log, one line per key the mirror receives
    """
    return f"""\
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/11     892.00B packdep/alasio/2.0.3/full.pack
INFO |   PUT     2/11      1.09KB packdep/httpx/0.28.1/full.pack
INFO |   PUT     3/11     761.00B packrepo/{VERSION}/full.pack
INFO |   PUT     4/11      33.00B wheel/demo/1.0/demo-1.0-py3-none-any.whl
INFO |   PUT     5/11     374.00B wheel/demo/index.html
INFO |   PUT     6/11      6.79KB wheel/flat.html
INFO |   PUT     7/11     528.00B wheel/index.html
INFO |   PUT     8/11      39.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO |   PUT     9/11     395.00B wheel/msgspec/index.html
INFO | [cos-main] {CHANNEL}: version={VERSION} 11 to upload (11.36KB), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT    10/11      22.00B packrepo/latest.pack  barrier
INFO |   PUT    11/11     527.00B manifest.json  manifest
"""


def upload_plan_log():
    """
    The log of one planned publication: the same entries, nothing written.

    Returns:
        str: The log, one WOULD PUT line per key the mirror would receive
    """
    return f"""\
============================================== UPLOAD ==============================================
INFO | UPLOAD
----------------------------- PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN -----------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> COS-MAIN
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
INFO | Update listing done
INFO | Update sync
INFO |   WOULD PUT    1/11     892.00B packdep/alasio/2.0.3/full.pack
INFO |   WOULD PUT    2/11      1.09KB packdep/httpx/0.28.1/full.pack
INFO |   WOULD PUT    3/11     761.00B packrepo/{VERSION}/full.pack
INFO |   WOULD PUT    4/11      33.00B wheel/demo/1.0/demo-1.0-py3-none-any.whl
INFO |   WOULD PUT    5/11     374.00B wheel/demo/index.html
INFO |   WOULD PUT    6/11      6.79KB wheel/flat.html
INFO |   WOULD PUT    7/11     528.00B wheel/index.html
INFO |   WOULD PUT    8/11      39.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO |   WOULD PUT    9/11     395.00B wheel/msgspec/index.html
INFO | [cos-main] {CHANNEL}: version={VERSION} 11 to upload (11.36KB), 0 unchanged, 0 to retire (0.00B)
INFO |   WOULD PUT   10/11      22.00B packrepo/latest.pack  barrier
INFO |   WOULD PUT   11/11     527.00B manifest.json  manifest
"""


class TestTheFiveRuns:
    """The five things one call can be, each with the whole log it writes.

    The two steps are stubbed: their own reports are tested with the steps, and
    the log here is the one the run adds around them.
    """

    @pytest.mark.trio
    async def test_the_whole_flow(self, run_dir, credentials_env, mirror, monkeypatch):
        """No argument: the generation, then its publication."""
        register_wheels(mirror)
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        real_generation(monkeypatch, mirror)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(config, client=credentials_env.client()).run_config()
        assert capture.concat() == generation_log(config, workspace_of()) + upload_log()
        assert [result.status for result in results] == ['ok']
        assert results[0].uploaded == 11
        assert f'pack/{CHANNEL}/manifest.json' in credentials_env.objects

    @pytest.mark.trio
    async def test_the_generation_alone(self, run_dir, credentials_env, mirror, monkeypatch):
        """--action=generate writes the workspace, and publishes nothing."""
        register_wheels(mirror)
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        real_generation(monkeypatch, mirror)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(action=STEP_GENERATE))
        assert capture.concat() == (
            generation_log(config, workspace_of())
            + f'INFO | Config "{config.file}": the upload is skipped\n')
        assert results is None
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_upload_alone(self, run_dir, credentials_env, mirror, monkeypatch):
        """--action=upload publishes the workspace on the disk, and generates nothing."""
        register_wheels(mirror)
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await trio.to_thread.run_sync(generate_workspace, config, mirror)
        assert capture.concat() == generated_workspace_log(config, workspace_of())
        real_generation(monkeypatch, mirror)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(action=STEP_UPLOAD))
        assert capture.concat() == (
            f'INFO | Config "{config.file}": the generation is skipped\n' + upload_log())
        assert [result.status for result in results] == ['ok']

    @pytest.mark.trio
    async def test_the_plan_of_the_generation(self, run_dir, credentials_env, mirror, monkeypatch):
        """--dry-run=generate reports the generation, and writes nothing."""
        register_wheels(mirror)
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        real_generation(monkeypatch, mirror)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(dry_run=STEP_GENERATE))
        assert capture.concat() == (
            generation_plan_log(config, workspace_of())
            + f'INFO | Config "{config.file}": the upload is skipped\n')
        assert results is None
        assert credentials_env.objects == {}

    @pytest.mark.trio
    async def test_the_plan_of_the_upload(self, run_dir, credentials_env, mirror, monkeypatch):
        """--dry-run=upload reports the publication, and sends nothing."""
        register_wheels(mirror)
        write_config(run_dir, remotes=ONE_AT_A_TIME)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await trio.to_thread.run_sync(generate_workspace, config, mirror)
        assert capture.concat() == generated_workspace_log(config, workspace_of())
        real_generation(monkeypatch, mirror)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(config, client=credentials_env.client()).run_config(
                steps=RunSteps(dry_run=STEP_UPLOAD))
        assert capture.concat() == (
            f'INFO | Config "{config.file}": the generation is skipped\n'
            f'INFO | Config "{config.file}": the upload is planned, nothing is written\n'
            + upload_plan_log())
        assert [result.status for result in results] == ['dry-run']
        assert credentials_env.objects == {}


# the environment prefix of the webdav remote of the full-run log tests
WEBDAV_ENV = 'ALASIO_TEST_WEBDAV'


@pytest.fixture
async def fake_pan123():
    """
    A fake 123pan WebDAV service for the full-run log tests.

    Yields:
        FakePan123WebDav: The service, its clients are closed when the test ends
    """
    service = FakePan123WebDav()
    try:
        yield service
    finally:
        await service.aclose()


def make_webdav_remote(fake_pan123, **kwargs):
    """
    The webdav remote of the fake 123pan service, one transfer at a time.

    One transfer at a time keeps the lines of a publication in the order of the
    manifest, which is what the whole log of a run is asserted against.

    Args:
        fake_pan123 (FakePan123WebDav): The service
        **kwargs: Overrides of the config fields

    Returns:
        WebDavRemote: The remote
    """
    fields = dict(
        BaseUrl=fake_pan123.base_url,
        DirectBaseUrl=fake_pan123.direct_base_url,
        EnvPrefix=WEBDAV_ENV,
        Concurrency=1,
    )
    fields.update(kwargs)
    return WebDavRemote(**fields)


def without_list_progress(log):
    """
    Drop the LIST progress lines from a captured log.

    The order of the listing requests and the total known when each one starts
    depend on how concurrent answers arrive; the listing lines have their own
    exact tests, so the whole-run assertions keep the rest of the log static.

    Args:
        log (str): Captured log of a run

    Returns:
        str: The log without its LIST progress lines
    """
    return re.sub(r'^INFO \|   LIST .*\n', '', log, flags=re.M)


def put_lines(log):
    """
    The PUT progress lines of a log, without their entry numbers.

    A concurrent publication numbers its entries in the order the writes take
    a slot, which trio schedules in any order; the key, size and note of each
    line are fixed, so the assertion checks that every PUT line was printed
    regardless of the order.

    Args:
        log (str): Captured log of a run

    Returns:
        list[str]: The sorted PUT lines, with `PUT n/total` reduced to `PUT`
    """
    return sorted(
        re.sub(r'^(INFO \|   PUT)\s+\d+/\d+\s+', r'\1 ', line)
        for line in log.splitlines()
        if line.startswith('INFO |   PUT '))


def expected_put_lines():
    """
    The PUT progress lines of the first publication, without their numbers.

    Returns:
        list[str]: The sorted expected PUT lines of the workspace
    """
    return sorted([
        'INFO |   PUT 892.00B packdep/alasio/2.0.3/full.pack',
        'INFO |   PUT 1.09KB packdep/httpx/0.28.1/full.pack',
        f'INFO |   PUT 761.00B packrepo/{VERSION}/full.pack',
        'INFO |   PUT 33.00B wheel/demo/1.0/demo-1.0-py3-none-any.whl',
        'INFO |   PUT 374.00B wheel/demo/index.html',
        'INFO |   PUT 6.79KB wheel/flat.html',
        'INFO |   PUT 528.00B wheel/index.html',
        'INFO |   PUT 39.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl',
        'INFO |   PUT 395.00B wheel/msgspec/index.html',
        'INFO |   PUT 22.00B packrepo/latest.pack  barrier',
        'INFO |   PUT 527.00B manifest.json  manifest',
    ])


def proof_lines(log):
    """
    The proof lines of the content files of a concurrent publication, sorted.

    A remote with Concurrency greater than one verifies the files in the order
    the proof batch completes them, which trio schedules in any order. Every
    line is printed once, and the SAME entry numbers are the positions of the
    files in the batch: the suite checks the set of lines with the numbers
    reduced to the marker, sorted, and the numbers themselves as a set.

    Args:
        log (str): Captured log of a run

    Returns:
        list[str]: The sorted proof lines between Update sync and the total
    """
    lines = without_list_progress(log).splitlines()
    start = lines.index('INFO | Update sync') + 1
    end = next(
        index for index, line in enumerate(lines)
        if line.startswith('INFO | readback:'))
    return sorted(
        re.sub(r'^(INFO \|   SAME)\s+\d+/\d+\s+', r'\1 ', line)
        for line in lines[start:end + 1]
    )


def before_proof(log):
    """
    The lines of a run up to the Update sync line, the part before the proof.

    Args:
        log (str): Captured log of a run

    Returns:
        str: The lines, each with its newline
    """
    lines = without_list_progress(log).splitlines()
    end = lines.index('INFO | Update sync') + 1
    return '\n'.join(lines[:end]) + '\n'


def after_proof(log):
    """
    The lines of a run from the total of the publication to the end.

    Args:
        log (str): Captured log of a run

    Returns:
        str: The lines, each with its newline
    """
    lines = without_list_progress(log).splitlines()
    start = next(
        index for index, line in enumerate(lines)
        if line.startswith('INFO | [pan123] '))
    return '\n'.join(lines[start:]) + '\n'


def proof_numbers(log):
    """
    The entry numbers of the SAME lines of a publication, sorted.

    Args:
        log (str): Captured log of a run

    Returns:
        list[int]: The numbers of the SAME lines, e.g. [1, 2, ... 11]
    """
    return sorted(
        int(number)
        for number in re.findall(r'^INFO \|   SAME\s+(\d+)/\d+\s+', log, re.M))


def webdav_upload_log(fake_pan123):
    """
    The log of one first publication to the fake 123pan service.

    The listing of the workspace before the first publication answers 404 and
    checks the base collection, so the warning of the failed attempt is part
    of the log of that run.

    Args:
        fake_pan123 (FakePan123WebDav): The service

    Returns:
        str: The log, one line per key the mirror receives
    """
    missing = f'{fake_pan123.base_url}/{CHANNEL}/'
    header = ' PUBLISH LMESZINC_REPO_MASTER -> PAN123 '.center(100, '-')
    return f"""\
============================================== UPLOAD ==============================================
INFO | UPLOAD
{header}
INFO | PUBLISH LMESZINC_REPO_MASTER -> PAN123
INFO | Update publish
INFO |   LIST    1/1              {CHANNEL}
WARNING | Request to "{missing}" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url '{missing}'
INFO | Update listing done
INFO | Update sync
INFO |   PUT     1/11     892.00B packdep/alasio/2.0.3/full.pack
INFO |   PUT     2/11      1.09KB packdep/httpx/0.28.1/full.pack
INFO |   PUT     3/11     761.00B packrepo/{VERSION}/full.pack
INFO |   PUT     4/11      33.00B wheel/demo/1.0/demo-1.0-py3-none-any.whl
INFO |   PUT     5/11     374.00B wheel/demo/index.html
INFO |   PUT     6/11      6.79KB wheel/flat.html
INFO |   PUT     7/11     528.00B wheel/index.html
INFO |   PUT     8/11      39.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl
INFO |   PUT     9/11     395.00B wheel/msgspec/index.html
INFO | [pan123] {CHANNEL}: version={VERSION} 11 to upload (11.36KB), 0 unchanged, 0 to retire (0.00B)
INFO |   PUT    10/11      22.00B packrepo/latest.pack  barrier
INFO |   PUT    11/11     527.00B manifest.json  manifest
"""


class TestWebDavWholeRun:
    """A whole run against a 123pan WebDAV remote, and the logs it writes."""

    @pytest.mark.trio
    async def test_the_whole_flow(self, run_dir, fake_pan123, mirror, monkeypatch):
        """No argument: the generation, then the publication through WebDavDriver."""
        register_wheels(mirror)
        write_config(run_dir, remotes={'pan123': make_webdav_remote(fake_pan123)})
        monkeypatch.setenv(f'{WEBDAV_ENV}_USERNAME', fake_pan123.username)
        monkeypatch.setenv(f'{WEBDAV_ENV}_PASSWORD', fake_pan123.password)
        config = read_config(run_dir)
        real_generation(monkeypatch, mirror)
        with logger.mock_capture_writer() as capture:
            results = await PackRun(config, client=fake_pan123.client()).run_config()
        assert capture.concat() == (
            generation_log(config, workspace_of()) + webdav_upload_log(fake_pan123))
        assert [result.status for result in results] == ['ok']
        assert results[0].remote == 'pan123'
        assert results[0].uploaded == 11
        assert f'{CHANNEL}/manifest.json' in fake_pan123.files

    @pytest.mark.trio
    async def test_a_second_upload_proves_through_both_channels(
            self, run_dir, fake_pan123, mirror, monkeypatch):
        """An unchanged rerun logs the two-sided proof and its summary."""
        register_wheels(mirror)
        # the direct link is bounded at 33 bytes: only the smallest wheel (33 B)
        # may be read back, the two WebDAV slots hold the largest files and the
        # rest of the batch is proven by the digest
        remote = make_webdav_remote(
            fake_pan123, ReadbackMaxBytes=33, Concurrency=2)
        write_config(run_dir, remotes={'pan123': remote})
        monkeypatch.setenv(f'{WEBDAV_ENV}_USERNAME', fake_pan123.username)
        monkeypatch.setenv(f'{WEBDAV_ENV}_PASSWORD', fake_pan123.password)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await trio.to_thread.run_sync(generate_workspace, config, mirror)
        assert capture.concat() == generated_workspace_log(config, workspace_of())
        publish_fixtures.prewarm_upload_runs(monkeypatch)
        with logger.mock_capture_writer() as first_capture:
            [first] = await PackRun(config, client=fake_pan123.client()).run_config(
                steps=RunSteps(action=STEP_UPLOAD))
        assert first.status == 'ok'
        assert first.uploaded == 11
        assert put_lines(first_capture.concat()) == expected_put_lines()
        demo = f'{CHANNEL}/wheel/demo/1.0/demo-1.0-py3-none-any.whl'
        fake_pan123.direct_gates = {demo: trio.Event()}
        results = []

        async def run():
            results.extend(await PackRun(config, client=fake_pan123.client()).run_config(
                steps=RunSteps(action=STEP_UPLOAD)))

        with logger.mock_capture_writer() as capture:
            with trio.fail_after(5):
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(run)
                    # hold the direct link of the smallest file until every
                    # file of the digest is proven, so both channels appear in
                    # the log of the one run
                    while capture.concat().count('  via webdav') < 8:
                        await trio.sleep(0)
                    fake_pan123.direct_gates[demo].set()
        log = capture.concat()
        assert before_proof(log) == f"""\
INFO | Config "{config.file}": the generation is skipped
============================================== UPLOAD ==============================================
INFO | UPLOAD
------------------------------ PUBLISH LMESZINC_REPO_MASTER -> PAN123 ------------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> PAN123
INFO | Update publish
INFO | Update listing done
INFO |   VARI                     packrepo/latest.pack  the stored object
INFO |   VARI                     manifest.json  the stored object
INFO | Update sync
"""
        assert after_proof(log) == f"""\
INFO | [pan123] {CHANNEL}: version={VERSION} 0 to upload (0.00B), 11 unchanged, 0 to retire (0.00B)
INFO |   SAME   10/11      22.00B packrepo/latest.pack  barrier
INFO |   SAME   11/11     527.00B manifest.json  manifest
"""
        assert proof_lines(log) == sorted([
            'INFO |   VARI                     packdep/alasio/2.0.3/full.pack  '
            'the stored object',
            'INFO |   VARI                     packdep/httpx/0.28.1/full.pack  '
            'the stored object',
            f'INFO |   VARI                     packrepo/{VERSION}/full.pack  '
            'the stored object',
            'INFO |   VARI                     wheel/demo/1.0/demo-1.0-py3-none-any.whl  '
            'the stored object',
            'INFO |   VARI                     wheel/demo/index.html  the stored object',
            'INFO |   VARI                     wheel/flat.html  the stored object',
            'INFO |   VARI                     wheel/index.html  the stored object',
            'INFO |   VARI                     '
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl  the stored object',
            'INFO |   VARI                     wheel/msgspec/index.html  the stored object',
            'INFO |   SAME 1.09KB packdep/httpx/0.28.1/full.pack  via webdav',
            'INFO |   SAME 33.00B wheel/demo/1.0/demo-1.0-py3-none-any.whl  via cdn',
            'INFO |   SAME 374.00B wheel/demo/index.html  via webdav',
            'INFO |   SAME 39.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl  '
            'via webdav',
            'INFO |   SAME 395.00B wheel/msgspec/index.html  via webdav',
            'INFO |   SAME 528.00B wheel/index.html  via webdav',
            'INFO |   SAME 6.79KB wheel/flat.html  via webdav',
            f'INFO |   SAME 761.00B packrepo/{VERSION}/full.pack  via webdav',
            'INFO |   SAME 892.00B packdep/alasio/2.0.3/full.pack  via webdav',
            'INFO | readback: 1 files, 0.0 MiB; digest: 8 files',
        ])
        assert proof_numbers(log) == list(range(1, 12))
        [second] = results
        assert second.status == 'ok'
        assert second.uploaded == 0
        assert second.skipped == 11

    @pytest.mark.trio
    async def test_a_failed_readback_falls_back_to_the_digest(
            self, run_dir, fake_pan123, mirror, monkeypatch):
        """A rerun whose direct link fails proves the object by 302 instead."""
        register_wheels(mirror)
        remote = make_webdav_remote(
            fake_pan123, ReadbackMaxBytes=33, Concurrency=2)
        write_config(run_dir, remotes={'pan123': remote})
        monkeypatch.setenv(f'{WEBDAV_ENV}_USERNAME', fake_pan123.username)
        monkeypatch.setenv(f'{WEBDAV_ENV}_PASSWORD', fake_pan123.password)
        config = read_config(run_dir)
        with logger.mock_capture_writer() as capture:
            await trio.to_thread.run_sync(generate_workspace, config, mirror)
        assert capture.concat() == generated_workspace_log(config, workspace_of())
        publish_fixtures.prewarm_upload_runs(monkeypatch)
        with logger.mock_capture_writer() as first_capture:
            [first] = await PackRun(config, client=fake_pan123.client()).run_config(
                steps=RunSteps(action=STEP_UPLOAD))
        assert first.status == 'ok'
        assert first.uploaded == 11
        assert put_lines(first_capture.concat()) == expected_put_lines()
        demo = f'{CHANNEL}/wheel/demo/1.0/demo-1.0-py3-none-any.whl'
        fake_pan123.direct_unavailable = True
        fake_pan123.direct_gates = {demo: trio.Event()}
        before = len(fake_pan123.requests)
        results = []

        async def run():
            results.extend(await PackRun(config, client=fake_pan123.client()).run_config(
                steps=RunSteps(action=STEP_UPLOAD)))

        with logger.mock_capture_writer() as capture:
            with trio.fail_after(5):
                async with trio.open_nursery() as nursery:
                    nursery.start_soon(run)
                    while capture.concat().count('  via webdav') < 8:
                        await trio.sleep(0)
                    fake_pan123.direct_gates[demo].set()
        log = capture.concat()
        assert before_proof(log) == f"""\
INFO | Config "{config.file}": the generation is skipped
============================================== UPLOAD ==============================================
INFO | UPLOAD
------------------------------ PUBLISH LMESZINC_REPO_MASTER -> PAN123 ------------------------------
INFO | PUBLISH LMESZINC_REPO_MASTER -> PAN123
INFO | Update publish
INFO | Update listing done
INFO |   VARI                     packrepo/latest.pack  the stored object
INFO |   VARI                     manifest.json  the stored object
INFO | Update sync
"""
        assert after_proof(log) == f"""\
INFO | [pan123] {CHANNEL}: version={VERSION} 0 to upload (0.00B), 11 unchanged, 0 to retire (0.00B)
INFO |   SAME   10/11      22.00B packrepo/latest.pack  barrier
INFO |   SAME   11/11     527.00B manifest.json  manifest
"""
        # the direct link answered the smallest file with an unavailable
        # object: the proof fell back to the WebDAV digest of the same run
        assert proof_lines(log) == sorted([
            'INFO |   VARI                     packdep/alasio/2.0.3/full.pack  '
            'the stored object',
            'INFO |   VARI                     packdep/httpx/0.28.1/full.pack  '
            'the stored object',
            f'INFO |   VARI                     packrepo/{VERSION}/full.pack  '
            'the stored object',
            'INFO |   VARI                     wheel/demo/1.0/demo-1.0-py3-none-any.whl  '
            'the stored object',
            'INFO |   VARI                     wheel/demo/index.html  the stored object',
            'INFO |   VARI                     wheel/flat.html  the stored object',
            'INFO |   VARI                     wheel/index.html  the stored object',
            'INFO |   VARI                     '
            'wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl  the stored object',
            'INFO |   VARI                     wheel/msgspec/index.html  the stored object',
            'INFO |   SAME 1.09KB packdep/httpx/0.28.1/full.pack  via webdav',
            'INFO |   SAME 33.00B wheel/demo/1.0/demo-1.0-py3-none-any.whl  via webdav',
            'INFO |   SAME 374.00B wheel/demo/index.html  via webdav',
            'INFO |   SAME 39.00B wheel/msgspec/0.22.0/msgspec-0.22.0-py3-none-any.whl  '
            'via webdav',
            'INFO |   SAME 395.00B wheel/msgspec/index.html  via webdav',
            'INFO |   SAME 528.00B wheel/index.html  via webdav',
            'INFO |   SAME 6.79KB wheel/flat.html  via webdav',
            f'INFO |   SAME 761.00B packrepo/{VERSION}/full.pack  via webdav',
            'INFO |   SAME 892.00B packdep/alasio/2.0.3/full.pack  via webdav',
            'INFO | readback: 0 files, 0.0 MiB; digest: 9 files',
        ])
        assert proof_numbers(log) == list(range(1, 12))
        # the direct link was asked for the smallest file and failed
        assert any(
            path == f'{fake_pan123.direct_base_path}/{demo}'
            for _method, path, _headers, _body in fake_pan123.requests[before:])
        [second] = results
        assert second.status == 'ok'
        assert second.uploaded == 0
        assert second.skipped == 11
