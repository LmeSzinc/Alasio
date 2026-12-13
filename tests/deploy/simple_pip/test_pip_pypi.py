"""
Tests for PipPypi: the pip install entry of a mod.

The index of the mod is an in-memory PyPI simple index served through an
httpx2.MockTransport client (MockIndex of tests.deploy.pip_download), and the
installer is the real SimplePip of the fake site-packages, so a test asserts
what a flow leaves on the disk without touching a mirror or the environment of
the test process.

The environment is never named by the caller: PipPypi reads it with
PythonProbe.from_current(), so a test substitutes the probe
(monkeypatch of pip_pypi.probe_current) with the environment of the fake
filesystem.

The decisions of one install: a distribution already at its pin is reported
without a request, a wheel of the pin is downloaded and installed otherwise,
and the versions compare by their text, the PEP 440 rule deciding only when
the two texts differ.
"""
import os
from types import SimpleNamespace

import pytest

from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.deploy.pip_download import pypi_file
from alasio.deploy.simple_pip import pip_pypi
from alasio.deploy.simple_pip.pip_pypi import PipPypi
from alasio.ext.cache import AsyncCacheOperation
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import file_read_bytes
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy.pip_download.test_pypi_file import MockIndex, make_client
from tests.deploy.simple_pip.conftest import (
    abs_path, build_wheel, create_dist, list_dist_infos, list_folders, site_packages
)

pytestmark = [
    pytest.mark.parallel,
]

# The mirrors of the fake mod: the PyPI simple index of a deployment
INDEX = 'https://pypi.example.com/simple'


class FakeMod:
    """
    Mod stand-in: a name, a root and an entry declaring an index.

    The entry is the real ModEntry, so the derived reads of PipPypi
    (pypi_mirrors and pypi_record_name) are the ones of a mounted mod.
    """

    def __init__(self, root, name='alas', mirrors=INDEX):
        """
        Args:
            root (str): Root of the mod, an absolute path
            name (str): Name of the mod
            mirrors (str): The declared index
        """
        self.name = name
        self.root = PathStr.new(root)
        self.entry = ModEntry(
            root=root,
            data=ModEntryModel.build(name=name, pypi_mirrors=mirrors),
        )


def make_mod(fake, mirrors=INDEX, name='alas', root='/mod'):
    """
    A FakeMod on the fake filesystem.

    Args:
        fake (FakeFilesystem): The active fake filesystem
        mirrors (str): The declared index
        name (str): Name of the mod
        root (str): Root of the mod, a path of the fake filesystem

    Returns:
        FakeMod: The mod, with an absolute root path of the fake filesystem
    """
    return FakeMod(abs_path(fake, root), name=name, mirrors=mirrors)


def make_probe(site):
    """
    A probe of the fake environment.

    The fields are the ones the installer of an instance reads off a
    PythonProbe; the site-packages is the folder of the fake filesystem the
    test installs into.

    Args:
        site (str): Path of the site-packages folder of the fake environment

    Returns:
        SimpleNamespace: The probe stand-in
    """
    return SimpleNamespace(
        python_executable='python.exe',
        site_packages=PathStr.new(site),
        cache_tag='cpython-38',
        platform='win-amd64',
        pointer_size=8,
        version_info=(3, 8),
    )


@pytest.fixture
def probe(fs, monkeypatch):
    """
    Substitute the environment of the process with the fake one.

    Returns:
        Callable: The api of the fake probe, see make_probe
    """
    site = site_packages(fs)
    fake = make_probe(site)
    monkeypatch.setattr(pip_pypi, 'probe_current', lambda: fake)
    return fake


class TestPipPypiWhenEnvironment:
    """The environment of an install is the one of this process."""

    @pytest.mark.trio
    async def test_the_environment_comes_from_the_probe(self, fs, monkeypatch):
        """The folder, the wheel area and the installer are all read off the
        probe: the caller names no environment."""
        site = site_packages(fs)
        probe = make_probe(site)
        monkeypatch.setattr(pip_pypi, 'probe_current', lambda: probe)

        pypi = PipPypi(make_mod(fs))
        assert pypi.site_packages == site
        assert pypi.path_wheels == f'{site}/.pip/wheels'

    @pytest.mark.trio
    async def test_the_probe_is_read_once(self, fs, monkeypatch):
        """One instance reads the interpreter once, whatever it reads afterwards
        (the folder, the wheel area, the installer)."""
        site = site_packages(fs)
        calls = []

        def probe_current():
            calls.append(1)
            return make_probe(site)

        monkeypatch.setattr(pip_pypi, 'probe_current', probe_current)
        pypi = PipPypi(make_mod(fs))
        assert pypi.site_packages == site
        assert pypi.path_wheels == f'{site}/.pip/wheels'
        assert pypi.installer is pypi.installer
        assert len(calls) == 1


class TestPipPypiWhenIndex:
    """The install of a pin served by the index of the mod."""

    @pytest.mark.trio
    async def test_install_downloads_and_installs_the_wheel(self, fs, probe, fake_compile):
        """One install fetches the wheel of the pin into the wheel area of the
        environment and installs it there."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/httpx-0.28.1-py3-none-any.whl', name='httpx', version='0.28.1')
        index.register('httpx', '0.28.1', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('httpx', '0.28.1') is True
        assert os.path.exists(f'{site}/.pip/wheels/httpx-0.28.1-py3-none-any.whl')
        assert 'httpx-0.28.1.dist-info' in list_folders(site)
        assert index.file_requests() == [
            f'{INDEX}/httpx/httpx-0.28.1-py3-none-any.whl']

    @pytest.mark.trio
    async def test_one_wheel_is_downloaded(self, fs, probe, fake_compile):
        """The running interpreter installs one wheel of a version: the second
        compatible wheel of the pin is not downloaded."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        preferred = build_wheel(
            '/w/one-1.0-py2.py3-none-any.whl', name='one', version='1.0')
        fallback = build_wheel(
            '/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        index.register(
            'one', '1.0', tags='py2.py3-none-any', content=file_read_bytes(preferred))
        index.register(
            'one', '1.0', tags='py3-none-any', content=file_read_bytes(fallback))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('one', '1.0') is True
        assert index.file_requests() == [f'{INDEX}/one/one-1.0-py2.py3-none-any.whl']
        assert 'one-1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_the_name_compares_normalized(self, fs, probe, fake_compile):
        """'Ruamel.YAML' and the page of 'ruamel-yaml' are the same
        distribution: the name is normalized before the page is requested."""
        fs.create_dir(probe.site_packages)
        index = MockIndex(INDEX)
        wheel = build_wheel(
            '/w/ruamel_yaml-0.18.6-py3-none-any.whl', name='ruamel.yaml', version='0.18.6')
        index.register('ruamel-yaml', '0.18.6', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('Ruamel.YAML', '0.18.6') is True
        assert index.page_requests() == [f'{INDEX}/ruamel-yaml/']

    @pytest.mark.trio
    async def test_a_satisfied_pin_costs_no_request(self, fs, probe):
        """A distribution the folder holds at its pin is reported True
        without a page request and without a download."""
        site = probe.site_packages
        create_dist(fs, {}, name='httpx', version='0.28.1')
        index = MockIndex(INDEX)

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with logger.mock_capture_writer() as capture:
            assert await pypi.install('httpx', '0.28.1') is True
        assert index.requests == []
        # nothing landed in the folder, the installation is the one it held
        assert list_folders(site) == ['httpx-0.28.1.dist-info']
        assert not os.path.exists(f'{site}/.pip')
        assert capture.fd.any_contains('The dependency "httpx==0.28.1" is already installed')

    @pytest.mark.trio
    async def test_a_satisfied_pin_needs_no_parser(self, fs, probe, monkeypatch):
        """The folder records the pin as it is written: the text compare
        answers the install, and the PEP 440 parser is not read."""
        create_dist(fs, {}, name='httpx', version='0.28.1')
        index = MockIndex(INDEX)

        def parse_version(text):
            raise AssertionError('the parser must not be read')

        monkeypatch.setattr(pip_pypi, 'parse_version', parse_version)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('httpx', '0.28.1') is True
        assert index.requests == []

    @pytest.mark.trio
    async def test_the_pep_440_equivalence_satisfies_a_pin(self, fs, probe):
        """'1.0.0' installed satisfies the pin '1.0': PEP 440 names one
        version with both texts, so nothing is downloaded."""
        site = probe.site_packages
        create_dist(fs, {}, name='httpx', version='1.0.0')
        index = MockIndex(INDEX)

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('httpx', '1.0') is True
        assert index.requests == []
        assert list_folders(site) == ['httpx-1.0.0.dist-info']

    @pytest.mark.trio
    async def test_the_installer_is_built_once(self, fs, probe, fake_compile):
        """The installer is built once per instance, from the probe of the
        environment, not once per distribution: a second install reuses it."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        for name in ('one', 'two'):
            wheel = build_wheel(f'/w/{name}-1.0-py3-none-any.whl', name=name, version='1.0')
            index.register(name, '1.0', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        installer = pypi.installer
        assert await pypi.install('one', '1.0') is True
        assert await pypi.install('two', '1.0') is True
        assert pypi.installer is installer
        assert list_dist_infos(site) == ['one-1.0.dist-info', 'two-1.0.dist-info']

    @pytest.mark.trio
    async def test_a_failed_probe_is_not_remembered(self, fs, fake_compile, monkeypatch):
        """A probe that fails leaves no environment behind: the next install
        probes again instead of reusing a failure."""
        site = site_packages(fs)
        fs.create_dir(site)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        index.register('one', '1.0', content=file_read_bytes(wheel))
        calls = []

        def probe_current():
            calls.append(1)
            if len(calls) == 1:
                raise ValueError('no python')
            return make_probe(site)

        monkeypatch.setattr(pip_pypi, 'probe_current', probe_current)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with pytest.raises(ValueError, match='no python'):
            await pypi.install('one', '1.0')
        assert await pypi.install('one', '1.0') is True
        assert len(calls) == 2
        assert 'one-1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_a_later_run_finds_the_installation(self, fs, probe, fake_compile):
        """The wheel of a pin stays in the area and the installation stays in
        the folder: a later run of the mod costs no request at all."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        index.register('one', '1.0', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('one', '1.0') is True
        assert len(index.file_requests()) == 1
        # a later run is a new instance over the same folder
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('one', '1.0') is True
        assert len(index.file_requests()) == 1
        assert len(index.page_requests()) == 1
        assert os.path.exists(f'{site}/.pip/wheels/one-1.0-py3-none-any.whl')


class TestPipPypiWhenShared:
    """One instance serves every pin: the reads of the run are made once."""

    @pytest.mark.trio
    async def test_the_folder_is_listed_once(self, fs, probe, monkeypatch):
        """The site-packages folder is scanned once for every install decision,
        not once per distribution."""
        site = probe.site_packages
        create_dist(fs, {}, name='one', version='1.0')
        create_dist(fs, {}, name='two', version='1.0')
        index = MockIndex(INDEX)
        listings = []
        pip_list_class = pip_pypi.PipList

        class CountingPipList(pip_list_class):
            """The listing of the folder, counted"""

            def list(self):
                listings.append(1)
                return super().list()

        monkeypatch.setattr(pip_pypi, 'PipList', CountingPipList)

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('one', '1.0') is True
        assert await pypi.install('two', '1.0') is True
        assert len(listings) == 1
        assert index.requests == []
        assert 'one-1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_an_injected_listing_is_not_scanned(self, fs, probe, monkeypatch):
        """A caller that listed the folder hands the mapping over: the instance
        scans nothing, and its install is recorded in that mapping."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        index.register('one', '1.0', content=file_read_bytes(wheel))
        listed = {}
        pip_list_class = pip_pypi.PipList

        class RefusedPipList(pip_list_class):
            """The listing of the folder, refused"""

            def list(self):
                raise AssertionError('an injected listing must not be scanned')

        monkeypatch.setattr(pip_pypi, 'PipList', RefusedPipList)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        AsyncCacheOperation.set(pypi, 'installed', listed)
        assert await pypi.install('one', '1.0') is True
        assert listed == {'one': '1.0'}
        assert 'one-1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_an_injected_listing_answers_a_satisfied_pin(self, fs, probe, monkeypatch):
        """A pin the injected mapping records costs no request and no install,
        the scan of the folder included."""
        index = MockIndex(INDEX)
        listed = {'httpx': '0.28.1'}
        pip_list_class = pip_pypi.PipList

        class RefusedPipList(pip_list_class):
            """The listing of the folder, refused"""

            def list(self):
                raise AssertionError('an injected listing must not be scanned')

        monkeypatch.setattr(pip_pypi, 'PipList', RefusedPipList)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        AsyncCacheOperation.set(pypi, 'installed', listed)
        assert await pypi.install('httpx', '0.28.1') is True
        assert index.requests == []

    @pytest.mark.trio
    async def test_the_fetcher_is_built_once(self, fs, probe, monkeypatch, fake_compile):
        """One fetcher serves every download of the instance: the mirror record
        is resolved once, not once per distribution."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        for name in ('one', 'two'):
            wheel = build_wheel(f'/w/{name}-1.0-py3-none-any.whl', name=name, version='1.0')
            index.register(name, '1.0', content=file_read_bytes(wheel))
        built = []
        fetcher_class = pypi_file.PypiFile

        class CountingPypiFile(fetcher_class):
            """The fetcher of the index, counted"""

            def __init__(self, *args, **kwargs):
                built.append(1)
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(pypi_file, 'PypiFile', CountingPypiFile)

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('one', '1.0') is True
        assert await pypi.install('two', '1.0') is True
        assert len(built) == 1
        assert list_dist_infos(site) == ['one-1.0.dist-info', 'two-1.0.dist-info']

    @pytest.mark.trio
    async def test_a_second_install_of_a_pin_is_answered_from_the_listing(
            self, fs, probe, fake_compile):
        """The pin an install just recorded is satisfied by the listing: a
        second install of it costs no request and no install."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        index.register('one', '1.0', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('one', '1.0') is True
        assert await pypi.install('one', '1.0') is True
        assert list_dist_infos(site) == ['one-1.0.dist-info']
        assert len(index.file_requests()) == 1
        assert len(index.page_requests()) == 1

    @pytest.mark.trio
    async def test_aclose_leaves_an_injected_client_open(self, fs, probe):
        """The client of the caller outlives the instance: aclose() closes only
        the client a fetcher created for itself."""
        index = MockIndex(INDEX)
        fs.create_dir(probe.site_packages)
        client = make_client(index)
        pypi = PipPypi(make_mod(fs), client=client)
        assert pypi.fetcher is pypi.fetcher
        await pypi.aclose()
        assert client.is_closed is False

    @pytest.mark.trio
    async def test_aclose_without_a_fetch(self, fs, probe):
        """An instance that fetched nothing holds no client: aclose() is a
        no-op rather than a failure."""
        pypi = PipPypi(make_mod(fs), client=make_client(MockIndex(INDEX)))
        await pypi.aclose()


class TestPipPypiWhenRealInstaller:
    """The install with the installer of the fake environment."""

    @pytest.mark.trio
    async def test_another_version_is_replaced(self, fs, probe, fake_compile):
        """A pin of another version is installed over the installed one: the
        new files land, the old ones and the old metadata go."""
        site = probe.site_packages
        create_dist(fs, {'httpx/old.py': b'OLD = True\n'}, name='httpx', version='0.27.0')
        index = MockIndex(INDEX)
        wheel = build_wheel(
            '/w/httpx-0.28.1-py3-none-any.whl',
            {'httpx/__init__.py': b'VERSION = "0.28.1"\n'},
            name='httpx', version='0.28.1')
        index.register('httpx', '0.28.1', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        assert await pypi.install('httpx', '0.28.1') is True
        assert file_read_bytes(f'{site}/httpx/__init__.py') == b'VERSION = "0.28.1"\n'
        assert not os.path.exists(f'{site}/httpx/old.py')
        assert 'httpx-0.28.1.dist-info' in list_folders(site)
        assert 'httpx-0.27.0.dist-info' not in list_folders(site)

    @pytest.mark.trio
    async def test_the_log_names_the_distribution(self, fs, probe, fake_compile):
        """The install reports the distribution and its pin, so a log of a
        flow says what landed."""
        fs.create_dir(probe.site_packages)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        index.register('one', '1.0', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with logger.mock_capture_writer() as capture:
            assert await pypi.install('one', '1.0') is True
        assert capture.fd.any_contains('Installed "one==1.0"')


class TestPipPypiWhenInvalid:
    """The installs the entry or the index can not serve."""

    @pytest.mark.trio
    async def test_without_index(self, fs):
        """A mod that declares no usable index refuses the instance, naming
        the mod."""
        with pytest.raises(ValueError, match='declares no usable pypi mirrors: "alas"'):
            PipPypi(make_mod(fs, mirrors=''))

    @pytest.mark.trio
    async def test_a_version_that_is_not_pep_440(self, fs, probe):
        """A version text that is not a PEP 440 version is refused before a
        request is made: nothing can be compared or installed."""
        index = MockIndex(INDEX)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with pytest.raises(ValueError, match='is not a PEP 440 version'):
            await pypi.install('httpx', 'not-a-version')
        assert index.requests == []

    @pytest.mark.trio
    async def test_a_name_that_is_a_path(self, fs, probe):
        """A name that is not a single safe path component is refused before
        a request is made: it names the folder of the index page."""
        index = MockIndex(INDEX)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with pytest.raises(ValueError):
            await pypi.install('../escape', '1.0')
        assert index.requests == []

    @pytest.mark.trio
    async def test_a_version_no_mirror_publishes(self, fs, probe):
        """A version the index does not publish is refused and nothing is
        installed: the page of the distribution exists, its version does
        not."""
        site = probe.site_packages
        fs.create_dir(site)
        index = MockIndex(INDEX)
        wheel = build_wheel('/w/httpx-0.28.1-py3-none-any.whl', name='httpx', version='0.28.1')
        index.register('httpx', '0.28.1', content=file_read_bytes(wheel))

        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with pytest.raises(ValueError, match='No wheel of "httpx==9.9.9"'):
            await pypi.install('httpx', '9.9.9')
        assert list_folders(site) == []
        assert index.file_requests() == []

    @pytest.mark.trio
    async def test_an_empty_version(self, fs, probe):
        """An empty version names no wheel: the install is refused without a
        request."""
        index = MockIndex(INDEX)
        pypi = PipPypi(make_mod(fs), client=make_client(index))
        with pytest.raises(ValueError):
            await pypi.install('httpx', '')
        assert index.requests == []
