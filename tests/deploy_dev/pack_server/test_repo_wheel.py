"""
Tests for the wheels of the published pins of a repo: repo_wheel.RepoWheel.

The step downloads every wheel of the pins of the latest commit that are not
pack dependencies to the private cache, and syncs them to the folder a client
installs from:

    {workspace}/.wheel_cache/{name}/{version}/*.whl   the cache
    {workspace}/wheel/{name}/{version}/*.whl          the pip index

The tests run the step on its own, the way repo.Repo wires it. The mirror is
the MockMirror of the fetch tests (an httpx2.MockTransport handler), the git
repo is a MockGitRepo of a linear chain.
"""
import hashlib
import threading
import time

import pytest

from alasio.deploy.pip_download.pypi_file import WheelHashError, WheelNotFoundError
from alasio.deploy_dev.pack import pack_wheel
from alasio.deploy_dev.pack._pack_cache import PackCache
from alasio.deploy_dev.pack_server import repo_base, repo_wheel
from alasio.deploy_dev.pack_server.model import WheelConfig
from alasio.deploy_dev.pack_server.repo_base import RepoBase
from alasio.deploy_dev.pack_server.repo_dep import RepoDep
from alasio.deploy_dev.pack_server.repo_wheel import RepoWheel
from alasio.ext.path.atomic import atomic_write
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.conftest import join_path
from tests.deploy_dev.pack_server.test_fetch_wheel import assert_log_unordered
from tests.deploy_dev.pack_server.test_repo import (
    PROVIDED_URL, PROXY, entry_source, make_config, make_proxy_config, make_repo, read_tree, register_wheels,
    requirement
)

pytestmark = [
    pytest.mark.parallel,
]

# folder of the workspace of the config in the run directory
WORKSPACE = 'pack/Author_Repo_master'

# folder of the private cache of the workspace
CACHE_ROOT = f'{WORKSPACE}/.wheel_cache'

# folder of the wheels a client installs with pip
WHEEL_ROOT = f'{WORKSPACE}/wheel'

# the provided pin of the tests: a compiled dependency, one wheel per platform
MSGS_WHEELS = (
    'msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl',
    'msgspec-0.22.0-cp38-cp38-win_amd64.whl',
)

# a second index the repo provides, for the tests of more than one provided pin
OTHER_URL = 'http://other.example/simple'

# the dependency file of the tests: the latest commit pins msgspec, a compiled
# dependency from the second index that the repo publishes
MSGS_REQUIREMENTS = {
    'c3': requirement('msgspec==0.22.0', f'{PROVIDED_URL}/'),
}


@pytest.fixture(autouse=True)
def fresh_wheel_cache(monkeypatch):
    """
    Fresh cache of the wheel pipeline for one test, see test_pack_wheel.
    """
    monkeypatch.setattr(pack_wheel, 'WHEEL_CACHE', PackCache())


class WheelFlow:
    """
    The provided wheels of a repo, for the tests.

    The flow of repo.Repo runs RepoWheel before the dependency packs and the
    repo tree; the tests of this module run the step on its own.
    """

    def __init__(self, repo, config=None, client=None):
        """
        Args:
            repo (MockGitRepo): Git repo to publish
            config (PackRepoModel, optional): Config of the repo. Defaults to
                None, the config of the tests
            client (httpx2.AsyncClient, optional): Client of the mock mirror
        """
        self.base = RepoBase(repo, config if config is not None else make_config(), client)
        self.wheel = RepoWheel(self.base)

    def run(self):
        """Fetch the wheels of the provided pins and sync them to the index."""
        self.wheel.run()

    def generate(self):
        """Run the step, the whole work of the step."""
        self.run()
        return self


def make_provided_repo(requirements=None, entry=None):
    """
    Build the repo of the published pin of the tests.

    Args:
        requirements (dict, optional): {commit: dependency file}, Defaults to
            None, MSGS_REQUIREMENTS
        entry (str, optional): Source of the mod entry. Defaults to None, an
            entry that declares no pack channel: every pin is published

    Returns:
        MockGitRepo: Repo of the tests
    """
    return make_repo(
        requirements if requirements is not None else MSGS_REQUIREMENTS,
        entry=entry if entry is not None else entry_source())


def register_msgspec_wheels(mirror):
    """
    Register the platform wheels of msgspec in the mock mirror.

    Args:
        mirror (MockMirror): Mirror to register the wheels in

    Returns:
        list[bytes]: Content of the wheels, in the order of MSGS_WHEELS
    """
    mirror.alias(PROVIDED_URL)
    return [
        mirror.register('msgspec', '0.22.0', tags='cp38-cp38-manylinux_2_17_x86_64'),
        mirror.register('msgspec', '0.22.0', tags='cp38-cp38-win_amd64'),
    ]


def cache_folder(run_dir, name, version):
    """
    Folder of a version in the private cache of the workspace.

    Returns:
        PathStr: {run}/pack/Author_Repo_master/.wheel_cache/{name}/{version}
    """
    return join_path(run_dir, CACHE_ROOT, name, version)


def published_folder(run_dir, name, version):
    """
    Folder of a version in the pip index of the workspace.

    Returns:
        PathStr: {run}/pack/Author_Repo_master/wheel/{name}/{version}
    """
    return join_path(run_dir, WHEEL_ROOT, name, version)


def wheel_flow_log(run_dir, name, version, wheels, index_url='http://provided.example/simple',
                   cache_skipped=False, copy_wheels=None, published_skipped=()):
    """Complete log of one RepoWheel run over one pin."""
    cache = cache_folder(run_dir, name, version)
    published = published_folder(run_dir, name, version)
    base = index_url[:-len('/simple')] if index_url.endswith('/simple') else index_url
    lines = [
        'INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built',
        f'INFO | [1/1] Fetching wheels of "{name}=={version}", index="{index_url}"',
    ]
    if cache_skipped:
        lines.extend(f'INFO | Wheel exists, skipped: "{join_path(cache, wheel)}"' for wheel in wheels)
    else:
        lines.append(f'INFO | Download index page: "{index_url}/{name}/"')
        lines.extend(
            f'INFO | Download wheel: "{base}/packages/{wheel}" -> "{join_path(cache, wheel)}"'
            for wheel in wheels
        )
    lines.append(f'INFO | [1/1] Publishing wheels of "{name}=={version}"')
    copy_wheels = wheels if copy_wheels is None else copy_wheels
    for wheel in wheels:
        if wheel in published_skipped:
            lines.append(f'INFO | Wheel exists, skipped: "{join_path(published, wheel)}"')
        elif wheel in copy_wheels:
            lines.append(
                f'INFO | Copy wheel: "{join_path(cache, wheel)}" -> "{join_path(published, wheel)}"')
    return '\n'.join(lines) + '\n'


class TestFetch:
    """The wheels of the provided pins, from their own index."""

    def test_every_wheel_of_the_pin(self, fs, run_dir, mirror):
        """Every wheel of the version is fetched and published, one per platform."""
        contents = register_msgspec_wheels(mirror)
        gen = WheelFlow(make_provided_repo(), client=mirror.client)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert_log_unordered(
            capture, wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS))

        # the cache of the version holds the page and the two wheels
        cache = cache_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(cache.iter_filenames()) == ['index.html', *MSGS_WHEELS]
        # the pip index holds the two wheels, and nothing else
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(published.iter_filenames()) == list(MSGS_WHEELS)

        wheels = gen.wheel.publish_files[('msgspec', '0.22.0')]
        assert [wheel.file.name for wheel in wheels] == list(MSGS_WHEELS)
        for wheel, content in zip(wheels, contents):
            assert wheel.file == cache.joinpath(wheel.file.name)
            assert wheel.hashes['sha256'] == hashlib.sha256(content).hexdigest()
            assert published.joinpath(wheel.file.name).atomic_read_bytes() == content

    def test_run_log(self, fs, run_dir, mirror):
        """The run reads the page once and logs every transfer and every copy."""
        register_msgspec_wheels(mirror)
        gen = WheelFlow(make_provided_repo(), client=mirror.client)

        with logger.mock_capture_writer() as capture:
            gen.generate()

        cache = cache_folder(run_dir, 'msgspec', '0.22.0')
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        # the two wheels of the version are fetched at once, see
        # WheelFetcher.fetch_async: their lines are the same set every run
        assert_log_unordered(capture, f"""\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl" -> "{cache}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{cache}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
INFO | [1/1] Publishing wheels of "msgspec==0.22.0"
INFO | Copy wheel: "{cache}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl" -> "{published}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | Copy wheel: "{cache}/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{published}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
""")
        # the index of the pin is the only page read, not the mirror of the
        # other dependencies
        assert [url for url in mirror.requests if url.endswith('/')] == [
            'http://provided.example/simple/msgspec/']

    def test_latest_only(self, fs, run_dir, mirror):
        """Only the pin of the latest commit is published, the lookbacks are not fetched."""
        register_wheels(mirror)
        mirror.alias(PROVIDED_URL)
        requirements = {
            'c1': requirement('httpx==0.27.7'),
            'c2': requirement('httpx==0.27.8'),
            'c3': requirement('httpx==0.28.1', f'{PROVIDED_URL}/'),
        }
        entry = entry_source()
        gen = WheelFlow(make_repo(requirements, entry=entry), client=mirror.client)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert_log_unordered(
            capture,
            wheel_flow_log(
                run_dir, 'httpx', '0.28.1',
                ('httpx-0.28.1-py3-none-any.whl',),
            ),
        )

        assert list(gen.wheel.publish_files) == [('httpx', '0.28.1')]
        assert cache_folder(run_dir, 'httpx', '0.28.1').isdir()
        assert not cache_folder(run_dir, 'httpx', '0.27.8').exists()
        assert not cache_folder(run_dir, 'httpx', '0.27.7').exists()
        # the page and the wheel of the latest version only
        assert 'http://provided.example/simple/httpx/' in mirror.requests
        assert 'http://mirror/httpx/' not in mirror.requests

    def test_missing_wheel(self, fs, run_dir, mirror):
        """A provided pin without a usable wheel fails the run before a file is copied."""
        mirror.alias(PROVIDED_URL)
        gen = WheelFlow(make_provided_repo(), client=mirror.client)

        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelNotFoundError) as e:
                gen.run()
        assert_log_unordered(capture, """\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
WARNING | Request to "http://provided.example/simple/msgspec/" failed (attempt 1/3): HTTPStatusError: Client error '404 Not Found' for url 'http://provided.example/simple/msgspec/'
""")

        assert str(e.value) == (
            'No usable wheel of the dependency "msgspec==0.22.0", '
            'the pip index cannot be generated: '
            'No index of "msgspec" in "http://provided.example/simple"')
        assert gen.wheel.publish_files == {}
        assert not join_path(run_dir, WHEEL_ROOT).exists()

    def test_hash_mismatch(self, fs, run_dir, mirror):
        """A wheel that does not match the hash of its link is refused, nothing is published."""
        mirror.alias(PROVIDED_URL)
        mirror.register('msgspec', '0.22.0', tags='cp38-cp38-win_amd64', digest='0' * 64)
        gen = WheelFlow(make_provided_repo(), client=mirror.client)

        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelHashError):
                gen.run()
        assert_log_unordered(capture, f"""\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/msgspec/0.22.0/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
WARNING | Request to "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" failed (attempt 1/3): WheelHashError: Hash of "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" does not match the index: a5cafb000f06d218b7fef7e7edc7480b5f135fd04f3917989a5da8e2418f9886 != 0000000000000000000000000000000000000000000000000000000000000000
WARNING | The wheels do not match the index snapshot, downloaded again: "{run_dir}/pack/Author_Repo_master/.wheel_cache/msgspec/0.22.0/index.html"
INFO | Download index page: "http://provided.example/simple/msgspec/"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/msgspec/0.22.0/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
WARNING | Request to "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" failed (attempt 1/3): WheelHashError: Hash of "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" does not match the index: a5cafb000f06d218b7fef7e7edc7480b5f135fd04f3917989a5da8e2418f9886 != 0000000000000000000000000000000000000000000000000000000000000000
""")

        assert not join_path(run_dir, WHEEL_ROOT).exists()
        assert gen.wheel.publish_files == {}

    def test_no_published_pin(self, fs, run_dir, mirror):
        """A repo whose latest pins are pack dependencies fetches and publishes nothing."""
        register_wheels(mirror)
        requirements = {'c3': requirement('httpx==0.28.1')}
        gen = WheelFlow(make_repo(requirements, entry=entry_source('httpx')), client=mirror.client)

        with logger.mock_capture_writer() as capture:
            gen.generate()
        assert capture.concat() == """\
INFO | Using pack_deps of module/config/_index/mod_entry.yaml at c3: httpx
"""
        assert mirror.requests == []
        assert gen.wheel.publish_files == {}
        assert not join_path(run_dir, CACHE_ROOT).exists()
        assert not join_path(run_dir, WHEEL_ROOT).exists()

    def test_every_non_pack_pin_is_published(self, fs, run_dir, mirror):
        """Every pin of the latest commit that is no pack dep is published from its own index."""
        register_msgspec_wheels(mirror)
        mirror.register('httpx', '0.28.1')
        requirements = {
            'c3': (
                requirement('httpx==0.28.1')
                + requirement('msgspec==0.22.0', f'{PROVIDED_URL}/')
            ),
        }
        gen = WheelFlow(make_repo(requirements, entry=entry_source()), client=mirror.client)

        with logger.mock_capture_writer():
            gen.run()

        # the pins are published in the order the dependency file reads them
        assert list(gen.wheel.publish_files) == [('httpx', '0.28.1'), ('msgspec', '0.22.0')]
        assert published_folder(run_dir, 'httpx', '0.28.1').joinpath(
            'httpx-0.28.1-py3-none-any.whl').isfile()
        for wheel in MSGS_WHEELS:
            assert published_folder(run_dir, 'msgspec', '0.22.0').joinpath(wheel).isfile()
        # each pin is fetched from the index its own annotation names
        assert 'http://mirror/httpx/' in mirror.requests
        assert f'{PROVIDED_URL}/msgspec/' in mirror.requests

    def test_pack_channel_is_not_published(self, fs, run_dir, mirror):
        """A version the pack step fetched is not published again as a wheel."""
        register_wheels(mirror)
        mirror.alias(PROVIDED_URL)
        requirements = {
            'c1': requirement('httpx==0.27.7'),
            'c2': requirement('httpx==0.27.8'),
            'c3': requirement('httpx==0.28.1', f'{PROVIDED_URL}/'),
        }
        # the entry declares httpx as a pack channel: the pack serves the
        # version, the wheel of it is not published
        entry = entry_source('httpx')
        base = RepoBase(make_repo(requirements, entry=entry), make_config(), mirror.client)
        with logger.mock_capture_writer() as capture:
            RepoDep(base).run()
        assert_log_unordered(capture, f"""\
INFO | Using pack_deps of module/config/_index/mod_entry.yaml at c3: httpx
INFO | [1/3] Fetching wheel of "httpx==0.28.1", index="http://provided.example/simple", role=target
INFO | Download index page: "http://provided.example/simple/httpx/"
INFO | Download wheel: "http://provided.example/packages/httpx-0.28.1-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/httpx/0.28.1/httpx-0.28.1-py3-none-any.whl"
INFO | [2/3] Fetching wheel of "httpx==0.27.8", index="http://mirror", role=historical
INFO | Download index page: "http://mirror/httpx/"
INFO | Download wheel: "http://mirror/packages/httpx-0.27.8-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/httpx/0.27.8/httpx-0.27.8-py3-none-any.whl"
INFO | [3/3] Fetching wheel of "httpx==0.27.7", index="http://mirror", role=historical
INFO | Download index page: "http://mirror/httpx/"
INFO | Download wheel: "http://mirror/packages/httpx-0.27.7-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/httpx/0.27.7/httpx-0.27.7-py3-none-any.whl"
INFO | Generating the dependency packs of "Author_Repo_master": 1 dependencies, 3 versions
INFO | [1/1] Building dependency packs of "httpx": 3 versions, target=0.28.1
INFO | Writing full pack: "{run_dir}/pack/Author_Repo_master/packdep/httpx/0.28.1/full.pack"
INFO | Writing update pack: 0.27.8 -> 0.28.1, "{run_dir}/pack/Author_Repo_master/packdep/httpx/0.28.1/update_0.27.8.pack"
INFO | Writing update pack: 0.27.7 -> 0.28.1, "{run_dir}/pack/Author_Repo_master/packdep/httpx/0.28.1/update_0.27.7.pack"
INFO | Dependency packs of "Author_Repo_master" generated
""")
        requests = list(mirror.requests)

        wheel = RepoWheel(base)
        with logger.mock_capture_writer() as capture:
            wheel.run()
        assert_log_unordered(capture, '')

        # the pack step already fetched the wheel, the second step asks for none
        assert mirror.requests == requests
        assert wheel.publish_files == {}


class TestWheelFilterConfig:
    """The Wheel.Python and Wheel.System lists of the config filter the fetch."""

    # every wheel registered in the mirror: two Python versions and two systems,
    # plus the pure python wheel that every target installs
    ALL_TAGS = (
        'cp38-cp38-win_amd64',
        'cp314-cp314-win_amd64',
        'cp314-cp314t-win_amd64',
        'cp314-cp314t-manylinux_2_17_x86_64',
        'py3-none-any',
    )

    @staticmethod
    def register(mirror):
        """Register one wheel of each tag of the tests in the mirror."""
        mirror.alias(PROVIDED_URL)
        for tags in TestWheelFilterConfig.ALL_TAGS:
            mirror.register('msgspec', '0.22.0', tags=tags)

    def test_only_the_selected_wheels_are_downloaded(self, fs, run_dir, mirror):
        """A configured target downloads only the wheels it installs."""
        self.register(mirror)
        config = make_config()
        config.Wheel = WheelConfig(Python=['cp314t'], System=['windows_x64'])
        gen = WheelFlow(make_provided_repo(), config=config, client=mirror.client)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert_log_unordered(capture, wheel_flow_log(
            run_dir, 'msgspec', '0.22.0',
            (
                'msgspec-0.22.0-cp314-cp314t-win_amd64.whl',
                'msgspec-0.22.0-py3-none-any.whl',
            ),
        ))

        selected = [
            'msgspec-0.22.0-cp314-cp314t-win_amd64.whl',
            'msgspec-0.22.0-py3-none-any.whl',
        ]
        cache = cache_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(cache.iter_filenames()) == sorted(['index.html', *selected])
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(published.iter_filenames()) == sorted(selected)
        wheels = gen.wheel.publish_files[('msgspec', '0.22.0')]
        assert sorted(wheel.file.name for wheel in wheels) == sorted(selected)
        # the other wheels of the version are not requested at all
        assert sorted(url for url in mirror.requests if url.endswith('.whl')) == sorted(
            f'http://provided.example/packages/{name}' for name in selected)

    def test_python_only_filter_leaves_every_system(self, fs, run_dir, mirror):
        """Wheel.Python alone filters the interpreter and keeps every platform."""
        self.register(mirror)
        config = make_config()
        config.Wheel = WheelConfig(Python=['cp314'])
        gen = WheelFlow(make_provided_repo(), config=config, client=mirror.client)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert_log_unordered(capture, wheel_flow_log(
            run_dir, 'msgspec', '0.22.0',
            (
                'msgspec-0.22.0-cp314-cp314-win_amd64.whl',
                'msgspec-0.22.0-py3-none-any.whl',
            ),
        ))

        # cp314 accepts the GIL wheel of win64, the free-threaded wheel and the
        # other platforms are not compatible with cp314
        selected = [
            'msgspec-0.22.0-cp314-cp314-win_amd64.whl',
            'msgspec-0.22.0-py3-none-any.whl',
        ]
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(published.iter_filenames()) == sorted(selected)

    def test_system_only_filter_leaves_every_python(self, fs, run_dir, mirror):
        """Wheel.System alone filters the platform and keeps every interpreter."""
        self.register(mirror)
        config = make_config()
        config.Wheel = WheelConfig(System=['windows_x64'])
        gen = WheelFlow(make_provided_repo(), config=config, client=mirror.client)
        with logger.mock_capture_writer() as capture:
            gen.run()
        assert_log_unordered(capture, wheel_flow_log(
            run_dir, 'msgspec', '0.22.0',
            (
                'msgspec-0.22.0-cp314-cp314t-win_amd64.whl',
                'msgspec-0.22.0-cp38-cp38-win_amd64.whl',
                'msgspec-0.22.0-cp314-cp314-win_amd64.whl',
                'msgspec-0.22.0-py3-none-any.whl',
            ),
        ))

        selected = [
            'msgspec-0.22.0-cp314-cp314-win_amd64.whl',
            'msgspec-0.22.0-cp314-cp314t-win_amd64.whl',
            'msgspec-0.22.0-cp38-cp38-win_amd64.whl',
            'msgspec-0.22.0-py3-none-any.whl',
        ]
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(published.iter_filenames()) == sorted(selected)

    def test_a_target_without_any_wheel_is_refused(self, fs, run_dir, mirror):
        """A filter that excludes every wheel of the version fails the pin."""
        mirror.alias(PROVIDED_URL)
        mirror.register('msgspec', '0.22.0', tags='cp38-cp38-win_amd64')
        config = make_config()
        config.Wheel = WheelConfig(Python=['cp314t'], System=['windows_x64'])
        gen = WheelFlow(make_provided_repo(), config=config, client=mirror.client)

        with logger.mock_capture_writer() as capture:
            with pytest.raises(WheelNotFoundError) as e:
                gen.run()
        assert_log_unordered(capture, """\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
""")

        assert 'matches the configured wheel filter' in str(e.value)
        assert gen.wheel.publish_files == {}
        assert not join_path(run_dir, WHEEL_ROOT).exists()


class TestProxy:
    """The downloads go through the client of the step, see RepoBase.fetch_client."""

    def test_wheels_through_the_proxy(self, fs, run_dir, mirror, monkeypatch):
        """A step without an injected client fetches with the client the proxy built."""
        register_msgspec_wheels(mirror)
        created = []

        def create_client(proxy):
            created.append(proxy)
            return mirror.client

        monkeypatch.setattr(repo_base, 'create_client', create_client)
        gen = WheelFlow(make_provided_repo(), config=make_proxy_config())

        with logger.mock_capture_writer() as capture:
            gen.generate()

        cache = cache_folder(run_dir, 'msgspec', '0.22.0')
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert_log_unordered(capture, f"""\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | Downloading the wheels through the proxy "{PROXY}"
INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl" -> "{cache}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{cache}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
INFO | [1/1] Publishing wheels of "msgspec==0.22.0"
INFO | Copy wheel: "{cache}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl" -> "{published}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | Copy wheel: "{cache}/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{published}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
""")
        # the wheels are the files of the mirror, fetched by the client the
        # proxy built, and the client is closed with the step
        assert created == [PROXY]
        assert sorted(published.iter_filenames()) == list(MSGS_WHEELS)
        assert mirror.client.is_closed is True

    def test_one_client_of_the_step(self, fs, run_dir, mirror, monkeypatch):
        """Without a proxy the step still fetches with one client of its own."""
        register_msgspec_wheels(mirror)
        created = []

        def create_client(proxy):
            created.append(proxy)
            return mirror.client

        monkeypatch.setattr(repo_base, 'create_client', create_client)
        gen = WheelFlow(make_provided_repo())

        with logger.mock_capture_writer() as capture:
            gen.generate()

        # the client is built once for the whole step, direct, and the two
        # wheels of the version go through it, at once (the order of the two
        # transfers is not part of the contract)
        assert created == ['']
        assert 'Downloading the wheels through the proxy' not in capture.concat()
        page, *wheels = mirror.requests
        assert page == 'http://provided.example/simple/msgspec/'
        assert sorted(wheels) == [
            'http://provided.example/packages/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl',
        ]
        assert mirror.client.is_closed is True


class TestSync:
    """The published files, verified against the cache."""

    def test_existing_copy_is_kept(self, fs, run_dir, mirror):
        """A published file with the sha256 of its cache file is kept as it is."""
        register_msgspec_wheels(mirror)
        repo = make_provided_repo()
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture, wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS))
        files = [published_folder(run_dir, 'msgspec', '0.22.0').joinpath(name)
                 for name in MSGS_WHEELS]
        stats = [file.stat().st_mtime_ns for file in files]
        cache = read_tree(cache_folder(run_dir, 'msgspec', '0.22.0'))
        published = read_tree(published_folder(run_dir, 'msgspec', '0.22.0'))
        requests = list(mirror.requests)

        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()

        assert_log_unordered(capture, f"""\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Wheel exists, skipped: "{cache_folder(run_dir, 'msgspec', '0.22.0')}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | Wheel exists, skipped: "{cache_folder(run_dir, 'msgspec', '0.22.0')}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
INFO | [1/1] Publishing wheels of "msgspec==0.22.0"
INFO | Wheel exists, skipped: "{published_folder(run_dir, 'msgspec', '0.22.0')}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | Wheel exists, skipped: "{published_folder(run_dir, 'msgspec', '0.22.0')}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
""")
        # nothing is read from the network, nothing is written
        assert mirror.requests == requests
        assert [file.stat().st_mtime_ns for file in files] == stats
        assert read_tree(cache_folder(run_dir, 'msgspec', '0.22.0')) == cache
        assert read_tree(published_folder(run_dir, 'msgspec', '0.22.0')) == published

    def test_truncated_copy_is_copied_again(self, fs, run_dir, mirror):
        """A published file of another size is not the copy: it is written again."""
        register_msgspec_wheels(mirror)
        repo = make_provided_repo()
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture, wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS))
        file = published_folder(run_dir, 'msgspec', '0.22.0').joinpath(MSGS_WHEELS[0])
        atomic_write(file, b'truncated')

        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()

        # the wheels of the cache are complete, the publication of the one the
        # disk lost is the only copy of the run. The publication of a version
        # runs its files concurrently, so the lines are pinned as a set
        cache = cache_folder(run_dir, 'msgspec', '0.22.0')
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(capture.concat().splitlines()) == sorted([
            'INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, '
            'no dependency pack is built',
            'INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"',
            f'INFO | Wheel exists, skipped: "{join_path(cache, MSGS_WHEELS[0])}"',
            f'INFO | Wheel exists, skipped: "{join_path(cache, MSGS_WHEELS[1])}"',
            'INFO | [1/1] Publishing wheels of "msgspec==0.22.0"',
            f'INFO | Copy wheel: "{join_path(cache, MSGS_WHEELS[0])}" -> '
            f'"{join_path(published, MSGS_WHEELS[0])}"',
            f'INFO | Wheel exists, skipped: "{join_path(published, MSGS_WHEELS[1])}"',
        ])
        assert file.atomic_read_bytes() == cache_folder(
            run_dir, 'msgspec', '0.22.0').joinpath(MSGS_WHEELS[0]).atomic_read_bytes()

    def test_same_size_copy_is_copied_again(self, fs, run_dir, mirror):
        """A published file of the right size but another content is written again."""
        register_msgspec_wheels(mirror)
        repo = make_provided_repo()
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture, wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS))
        file = published_folder(run_dir, 'msgspec', '0.22.0').joinpath(MSGS_WHEELS[1])
        content = file.atomic_read_bytes()
        atomic_write(file, b'\x00' * len(content))

        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()

        # the cache is complete, and the publication replaces the one file that
        # does not match the cache. The publication runs its files concurrently,
        # so the lines are pinned as a set
        cache = cache_folder(run_dir, 'msgspec', '0.22.0')
        published = published_folder(run_dir, 'msgspec', '0.22.0')
        assert sorted(capture.concat().splitlines()) == sorted([
            'INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, '
            'no dependency pack is built',
            'INFO | [1/1] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"',
            f'INFO | Wheel exists, skipped: "{join_path(cache, MSGS_WHEELS[0])}"',
            f'INFO | Wheel exists, skipped: "{join_path(cache, MSGS_WHEELS[1])}"',
            'INFO | [1/1] Publishing wheels of "msgspec==0.22.0"',
            f'INFO | Copy wheel: "{join_path(cache, MSGS_WHEELS[1])}" -> '
            f'"{join_path(published, MSGS_WHEELS[1])}"',
            f'INFO | Wheel exists, skipped: "{join_path(published, MSGS_WHEELS[0])}"',
        ])
        assert file.atomic_read_bytes() == content

    def test_the_wheels_are_synced_at_once(self, fs, run_dir, mirror, monkeypatch):
        """The files of the run are verified in parallel, a few at a time.

        The work of one file is a read of the disk that usually ends in a skip,
        so a run over an up to date workspace would otherwise read gigabytes one
        after another.
        """
        register_msgspec_wheels(mirror)
        repo = make_provided_repo()
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture, wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS))

        in_flight = []
        peak = []
        lock = threading.Lock()
        original = repo_wheel._is_synced

        def slow(target, sha256):
            with lock:
                in_flight.append(1)
                peak.append(len(in_flight))
            # long enough for the file of the other thread to arrive: the step
            # starts both tasks before either read answers
            time.sleep(0.1)
            try:
                return original(target, sha256)
            finally:
                with lock:
                    in_flight.pop()

        monkeypatch.setattr(repo_wheel, '_is_synced', slow)
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture,
            wheel_flow_log(
                run_dir, 'msgspec', '0.22.0', MSGS_WHEELS,
                cache_skipped=True, published_skipped=MSGS_WHEELS,
            ),
        )

        # both wheels are verified at the same time, and the worker threads
        # keep the peak under the limit of the step
        assert max(peak) == 2
        assert max(peak) <= repo_wheel.SYNC_CONCURRENT

    def test_a_failed_copy_is_reported_and_the_others_are_written(
            self, fs, run_dir, mirror, monkeypatch):
        """A file that cannot be written names itself and stops no other file."""
        register_msgspec_wheels(mirror)
        repo = make_provided_repo()
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture, wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS))
        failed = published_folder(run_dir, 'msgspec', '0.22.0').joinpath(MSGS_WHEELS[0])
        kept = published_folder(run_dir, 'msgspec', '0.22.0').joinpath(MSGS_WHEELS[1])
        failed.file_remove()
        kept.file_remove()
        original = repo_wheel.atomic_copy

        def copy(source, target, **kwargs):
            if target == failed:
                raise OSError(f'disk is full: {target}')
            original(source, target, **kwargs)

        monkeypatch.setattr(repo_wheel, 'atomic_copy', copy)
        with logger.mock_capture_writer() as capture:
            with pytest.raises(OSError) as e:
                WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(
            capture,
            wheel_flow_log(run_dir, 'msgspec', '0.22.0', MSGS_WHEELS, cache_skipped=True),
        )

        assert str(failed) in str(e.value)
        assert 'disk is full' in str(e.value)
        # the other file of the run was still written
        assert not failed.exists()
        assert kept.atomic_read_bytes() == cache_folder(
            run_dir, 'msgspec', '0.22.0').joinpath(MSGS_WHEELS[1]).atomic_read_bytes()

    def test_a_pin_is_written_before_the_next_one_starts(self, fs, run_dir, mirror):
        """The line of a pin heads its own writes, not a run of lines to come.

        The wheels of one pin are verified and copied at once, and the next pin
        starts once they are written: a log reads one pin after another instead
        of announcing all of them and then working.
        """
        other = mirror.alias(OTHER_URL)
        register_msgspec_wheels(mirror)
        mirror.register('httpx', '0.28.1')
        requirements = {
            'c3': (requirement('httpx==0.28.1', f'{other}/')
                   + requirement('msgspec==0.22.0', f'{PROVIDED_URL}/')),
        }
        repo = make_repo(requirements, entry=entry_source())
        with logger.mock_capture_writer() as capture:
            WheelFlow(repo, client=mirror.client).generate()

        lines = capture.concat().splitlines()
        first = lines.index('INFO | [1/2] Publishing wheels of "httpx==0.28.1"')
        second = lines.index('INFO | [2/2] Publishing wheels of "msgspec==0.22.0"')
        httpx = [index for index, line in enumerate(lines)
                 if line.startswith('INFO | Copy wheel') and 'httpx-0.28.1' in line]
        msgspec = [index for index, line in enumerate(lines)
                   if line.startswith('INFO | Copy wheel') and 'msgspec-0.22.0' in line]
        # the copies of the first pin sit between the two heads, the copies of
        # the second one follow their own head
        assert first < min(httpx) and max(httpx) < second < min(msgspec)

    def test_a_failed_pin_stops_the_pins_after_it(self, fs, run_dir, mirror, monkeypatch):
        """A pin that cannot be written ends the step, the next one is not started."""
        other = mirror.alias(OTHER_URL)
        register_msgspec_wheels(mirror)
        mirror.register('httpx', '0.28.1')
        requirements = {
            'c3': (requirement('httpx==0.28.1', f'{other}/')
                   + requirement('msgspec==0.22.0', f'{PROVIDED_URL}/')),
        }
        repo = make_repo(requirements, entry=entry_source())
        original = repo_wheel._sync_wheel

        def sync(source, target, sha256):
            if 'httpx' in target.name:
                raise OSError(f'disk is full: {target}')
            return original(source, target, sha256)

        monkeypatch.setattr(repo_wheel, '_sync_wheel', sync)
        cache_httpx = cache_folder(run_dir, 'httpx', '0.28.1')
        cache_msgspec = cache_folder(run_dir, 'msgspec', '0.22.0')
        with logger.mock_capture_writer() as capture:
            with pytest.raises(OSError) as e:
                WheelFlow(repo, client=mirror.client).generate()
        assert_log_unordered(capture, f"""\
INFO | No pack_deps declared by module/config/_index/mod_entry.yaml at c3, no dependency pack is built
INFO | [1/2] Fetching wheels of "httpx==0.28.1", index="http://other.example/simple"
INFO | Download index page: "http://other.example/simple/httpx/"
INFO | Download wheel: "http://other.example/packages/httpx-0.28.1-py3-none-any.whl" -> "{cache_httpx}/httpx-0.28.1-py3-none-any.whl"
INFO | [2/2] Fetching wheels of "msgspec==0.22.0", index="http://provided.example/simple"
INFO | Download index page: "http://provided.example/simple/msgspec/"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-win_amd64.whl" -> "{cache_msgspec}/msgspec-0.22.0-cp38-cp38-win_amd64.whl"
INFO | Download wheel: "http://provided.example/packages/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl" -> "{cache_msgspec}/msgspec-0.22.0-cp38-cp38-manylinux_2_17_x86_64.whl"
INFO | [1/2] Publishing wheels of "httpx==0.28.1"
""")

        assert 'disk is full' in str(e.value)
        # the wheels of the second pin are not published at all
        assert not published_folder(run_dir, 'msgspec', '0.22.0').exists()
