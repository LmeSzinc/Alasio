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
from time import time
from types import SimpleNamespace

import httpx2
import pytest

from alasio.config.entry.mod_entry import ModEntry, ModEntryModel
from alasio.deploy.httpclient.probe_db import EXHAUSTED_RESULT, load_result, save_exhausted
from alasio.deploy.httpclient.probe_mirrors import AllMirrorsFailedError, Mirrors
from alasio.deploy.pip_download import pypi_file
from alasio.deploy.pip_download.pypi_file import PypiFile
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
from tests.deploy_dev.pack.conftest import FakeMirrorTable

pytestmark = [
    pytest.mark.parallel,
]

# The mirrors of the fake mod: the PyPI simple index of a deployment
INDEX = 'https://pypi.example.com/simple'

# The wheel index the update server of the mod publishes: the page of a
# distribution is the static file index.html of the pack server
PROVIDE = 'https://pack.example.com/alas/LmeSzinc_Alasio_master/wheel'

# A public mirror set of two mirrors in one group: the set keeps a record in
# probe_db (a single mirror set keeps none, see probe_db)
PUBLIC_A = 'https://a.pypi.example.com/simple'
PUBLIC_B = 'https://b.pypi.example.com/simple'
PUBLIC = {'public': {'a': PUBLIC_A, 'b': PUBLIC_B}}


class FakeMod:
    """
    Mod stand-in: a name, a root and an entry declaring the index sets.

    The entry is the real ModEntry, so the derived reads of PipPypi
    (pypi_mirrors, provide_pypi_mirrors and their record names) are the ones
    of a mounted mod.
    """

    def __init__(self, root, name='alas', mirrors=INDEX, provide_mirrors=''):
        """
        Args:
            root (str): Root of the mod, an absolute path
            name (str): Name of the mod
            mirrors (str | dict): The declared public pypi mirrors
            provide_mirrors (str | dict): The declared provide pypi mirrors
        """
        self.name = name
        self.root = PathStr.new(root)
        self.entry = ModEntry(
            root=root,
            data=ModEntryModel.build(
                name=name, pypi_mirrors=mirrors,
                provide_pypi_mirrors=provide_mirrors),
        )


def make_mod(fake, mirrors=INDEX, provide_mirrors='', name='alas', root='/mod'):
    """
    A FakeMod on the fake filesystem.

    Args:
        fake (FakeFilesystem): The active fake filesystem
        mirrors (str | dict): The declared public pypi mirrors
        provide_mirrors (str | dict): The declared provide pypi mirrors
        name (str): Name of the mod
        root (str): Root of the mod, a path of the fake filesystem

    Returns:
        FakeMod: The mod, with an absolute root path of the fake filesystem
    """
    return FakeMod(
        abs_path(fake, root), name=name, mirrors=mirrors,
        provide_mirrors=provide_mirrors)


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


@pytest.fixture(autouse=True)
def record_table():
    """
    The in-memory record table of the probes, restored after the test.

    A single mirror set keeps no record anyway (probe_db); the sets with a
    record of their own read this table, so no test touches the gui.db of
    the machine.
    """
    original = PypiFile.RECORD_TABLE
    PypiFile.RECORD_TABLE = FakeMirrorTable()
    yield PypiFile.RECORD_TABLE
    PypiFile.RECORD_TABLE = original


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


class TestPipPypiWhenProvide:
    """The provide wheel index published by the update server of the mod."""

    @pytest.mark.trio
    async def test_a_provide_pin_requests_the_html_page(self, fs, probe, fake_compile):
        """provide=True requests the page as the index.html file of the
        provide index and installs the wheel; the public mirrors stay
        untouched."""
        site = probe.site_packages
        fs.create_dir(site)
        public = MockIndex(INDEX)
        provide = MockIndex(PROVIDE, relative=True)
        wheel = build_wheel('/w/httpx-0.28.1-py3-none-any.whl', name='httpx', version='0.28.1')
        provide.register('httpx', '0.28.1', content=file_read_bytes(wheel))
        public.register('httpx', '0.28.1', content=file_read_bytes(wheel))

        pypi = PipPypi(
            make_mod(fs, mirrors=INDEX, provide_mirrors=PROVIDE),
            client=make_client(public, provide))
        assert await pypi.install('httpx', '0.28.1', provide=True) is True
        assert provide.requests == [
            ('GET', f'{PROVIDE}/httpx/index.html'),
            ('GET', f'{PROVIDE}/httpx/httpx-0.28.1-py3-none-any.whl'),
        ]
        assert public.requests == []
        assert 'httpx-0.28.1.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_a_failed_provide_pin_falls_back_to_the_public_mirrors(
            self, fs, probe, fake_compile):
        """A provide index without the distribution falls back to the public
        mirrors: the warning names the failed set and the pin installs."""
        site = probe.site_packages
        fs.create_dir(site)
        public = MockIndex(INDEX)
        provide = MockIndex(PROVIDE, relative=True)
        wheel = build_wheel('/w/httpx-0.28.1-py3-none-any.whl', name='httpx', version='0.28.1')
        public.register('httpx', '0.28.1', content=file_read_bytes(wheel))

        pypi = PipPypi(
            make_mod(fs, mirrors=INDEX, provide_mirrors=PROVIDE),
            client=make_client(public, provide))
        with logger.mock_capture_writer() as capture:
            assert await pypi.install('httpx', '0.28.1', provide=True) is True
        assert ('GET', f'{PROVIDE}/httpx/index.html') in provide.requests
        assert public.page_requests() == [f'{INDEX}/httpx/']
        assert capture.fd.any_contains(
            '"httpx==0.28.1" is not served by the provide mirrors')
        assert 'httpx-0.28.1.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_a_failed_public_pin_falls_back_to_the_provide_index(
            self, fs, probe, fake_compile):
        """A pin without a source tries the public mirrors first and falls back
        to the provide index when the public mirrors do not serve it."""
        site = probe.site_packages
        fs.create_dir(site)
        public = MockIndex(INDEX)
        provide = MockIndex(PROVIDE, relative=True)
        wheel = build_wheel('/w/numpy-2.1.0-py3-none-any.whl', name='numpy', version='2.1.0')
        provide.register('numpy', '2.1.0', content=file_read_bytes(wheel))

        pypi = PipPypi(
            make_mod(fs, mirrors=INDEX, provide_mirrors=PROVIDE),
            client=make_client(public, provide))
        with logger.mock_capture_writer() as capture:
            assert await pypi.install('numpy', '2.1.0') is True
        assert public.page_requests() == [f'{INDEX}/numpy/']
        assert ('GET', f'{PROVIDE}/numpy/index.html') in provide.requests
        assert capture.fd.any_contains(
            '"numpy==2.1.0" is not served by the pypi mirrors')
        assert 'numpy-2.1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_both_sets_failing_raises_the_preferred_failure(self, fs, probe):
        """Both sets fail: the exception of the preferred set is the answer and
        the switch is logged."""
        site = probe.site_packages
        fs.create_dir(site)
        public = MockIndex(INDEX)
        provide = MockIndex(PROVIDE, relative=True)

        pypi = PipPypi(
            make_mod(fs, mirrors=INDEX, provide_mirrors=PROVIDE),
            client=make_client(public, provide))
        with logger.mock_capture_writer() as capture:
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await pypi.install('httpx', '0.28.1', provide=True)
        assert PROVIDE in str(excinfo.value)
        assert ('GET', f'{PROVIDE}/httpx/index.html') in provide.requests
        assert public.page_requests() == [f'{INDEX}/httpx/']
        assert capture.fd.any_contains(
            '"httpx==0.28.1" is not served by the provide mirrors')
        assert list_folders(site) == []

    @pytest.mark.trio
    async def test_provide_only_installs(self, fs, probe, fake_compile):
        """A mod that declares only provide mirrors installs the pins of both
        sources from them."""
        site = probe.site_packages
        fs.create_dir(site)
        provide = MockIndex(PROVIDE, relative=True)
        for name in ('one', 'two'):
            wheel = build_wheel(f'/w/{name}-1.0-py3-none-any.whl', name=name, version='1.0')
            provide.register(name, '1.0', content=file_read_bytes(wheel))

        pypi = PipPypi(
            make_mod(fs, mirrors='', provide_mirrors=PROVIDE),
            client=make_client(provide))
        assert pypi.mirrors is None
        assert await pypi.install('one', '1.0') is True
        assert await pypi.install('two', '1.0', provide=True) is True
        assert ('GET', f'{PROVIDE}/one/index.html') in provide.requests
        assert ('GET', f'{PROVIDE}/two/index.html') in provide.requests
        assert list_dist_infos(site) == ['one-1.0.dist-info', 'two-1.0.dist-info']


class TestPipPypiWhenExhausted:
    """The EXHAUSTED sentinel of the public mirror record."""

    @staticmethod
    def make_indexes():
        """
        Returns:
            tuple[MockIndex, MockIndex, MockIndex]: The two public mirrors
                and the provide index
        """
        return (
            MockIndex(PUBLIC_A),
            MockIndex(PUBLIC_B),
            MockIndex(PROVIDE, relative=True),
        )

    @pytest.mark.trio
    async def test_a_network_failure_of_the_public_set_is_recorded(
            self, fs, probe, record_table, fake_compile):
        """A public set failing at the network level is recorded as EXHAUSTED
        and the pin is served by the provide index; the next pin without a
        source requests the provide index directly."""
        site = probe.site_packages
        fs.create_dir(site)
        first, second, provide = self.make_indexes()
        for name in ('one', 'two'):
            wheel = build_wheel(f'/w/{name}-1.0-py3-none-any.whl', name=name, version='1.0')
            provide.register(name, '1.0', content=file_read_bytes(wheel))
        mod = make_mod(fs, mirrors=PUBLIC, provide_mirrors=PROVIDE)
        pypi = PipPypi(mod, client=make_client(first, second, provide))

        assert await pypi.install('one', '1.0') is True
        row = record_table.select_one(scene='pypi', name=mod.entry.pypi_record_name)
        assert row is not None
        assert row.result == EXHAUSTED_RESULT
        assert row.digest == Mirrors.from_input(PUBLIC).digest

        first.requests.clear()
        second.requests.clear()
        provide.requests.clear()
        assert await pypi.install('two', '1.0') is True
        assert first.requests == []
        assert second.requests == []
        assert ('GET', f'{PROVIDE}/two/index.html') in provide.requests
        assert list_dist_infos(site) == ['one-1.0.dist-info', 'two-1.0.dist-info']

    @pytest.mark.trio
    async def test_a_served_public_mirror_clears_the_sentinel(
            self, fs, probe, record_table, fake_compile):
        """A pin the provide index does not have still falls back to the
        public mirrors while the sentinel is set; the public mirror that
        serves it is recorded over the sentinel."""
        site = probe.site_packages
        fs.create_dir(site)
        first, second, provide = self.make_indexes()
        wheel = build_wheel(
            '/w/two-1.0-py3-none-any.whl', name='two', version='1.0')
        first.register('two', '1.0', content=file_read_bytes(wheel))
        mod = make_mod(fs, mirrors=PUBLIC, provide_mirrors=PROVIDE)
        mirrors = Mirrors.from_input(PUBLIC)
        table = record_table
        save_exhausted('pypi', mod.entry.pypi_record_name, mirrors, table=table)

        pypi = PipPypi(mod, client=make_client(first, second, provide))
        assert await pypi.install('two', '1.0') is True
        assert ('GET', f'{PROVIDE}/two/index.html') in provide.requests
        assert ('GET', f'{PUBLIC_A}/two/') in first.requests
        assert second.requests == []
        assert load_result('pypi', mod.entry.pypi_record_name, mirrors, table=table) == 'a'
        assert 'two-1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_a_wheel_not_found_does_not_mark_the_set(
            self, fs, probe, record_table, fake_compile):
        """A public mirror that answers the page but has no wheel of the pin
        is no exhaustion of the set: no sentinel is written and the provide
        index still serves the pin."""
        site = probe.site_packages
        fs.create_dir(site)
        first, second, provide = self.make_indexes()
        first.register('one', '9.9.9')
        second.register('one', '9.9.9')
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        provide.register('one', '1.0', content=file_read_bytes(wheel))
        mod = make_mod(fs, mirrors=PUBLIC, provide_mirrors=PROVIDE)
        table = record_table
        pypi = PipPypi(mod, client=make_client(first, second, provide))

        assert await pypi.install('one', '1.0') is True
        assert table.select_one(scene='pypi', name=mod.entry.pypi_record_name) is None
        assert ('GET', f'{PROVIDE}/one/index.html') in provide.requests
        assert 'one-1.0.dist-info' in list_folders(site)

    @pytest.mark.trio
    async def test_no_provide_set_writes_no_sentinel(self, fs, probe, record_table):
        """Without provide mirrors there is nothing to fall back to: the
        public exhaustion is not recorded."""
        fs.create_dir(probe.site_packages)
        first, second, _ = self.make_indexes()
        mod = make_mod(fs, mirrors=PUBLIC, provide_mirrors='')
        table = record_table
        pypi = PipPypi(mod, client=make_client(first, second))
        with pytest.raises(AllMirrorsFailedError):
            await pypi.install('one', '1.0')
        assert table.select_one(scene='pypi', name=mod.entry.pypi_record_name) is None

    @pytest.mark.trio
    async def test_an_expired_sentinel_follows_the_source_again(
            self, fs, probe, record_table, fake_compile):
        """An expired sentinel is no hint: a pin without a source requests the
        public mirrors first and the served mirror is recorded over it."""
        site = probe.site_packages
        fs.create_dir(site)
        first, second, provide = self.make_indexes()
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        first.register('one', '1.0', content=file_read_bytes(wheel))
        provide.register('one', '1.0', content=file_read_bytes(wheel))
        mod = make_mod(fs, mirrors=PUBLIC, provide_mirrors=PROVIDE)
        mirrors = Mirrors.from_input(PUBLIC)
        table = record_table
        table.seed(
            scene='pypi', name=mod.entry.pypi_record_name, digest=mirrors.digest,
            result=EXHAUSTED_RESULT, expire=int(time()) - 1)
        pypi = PipPypi(mod, client=make_client(first, second, provide))

        assert await pypi.install('one', '1.0') is True
        assert ('GET', f'{PUBLIC_A}/one/') in first.requests
        assert provide.requests == []
        assert load_result('pypi', mod.entry.pypi_record_name, mirrors, table=table) == 'a'

    @pytest.mark.trio
    async def test_a_sentinel_of_another_mirror_structure_is_ignored(
            self, fs, probe, record_table, fake_compile):
        """A sentinel written for another mirror structure is no hint: the
        pin follows its source again."""
        site = probe.site_packages
        fs.create_dir(site)
        first, second, provide = self.make_indexes()
        wheel = build_wheel('/w/one-1.0-py3-none-any.whl', name='one', version='1.0')
        first.register('one', '1.0', content=file_read_bytes(wheel))
        provide.register('one', '1.0', content=file_read_bytes(wheel))
        mod = make_mod(fs, mirrors=PUBLIC, provide_mirrors=PROVIDE)
        table = record_table
        table.seed(
            scene='pypi', name=mod.entry.pypi_record_name, digest='stale',
            result=EXHAUSTED_RESULT)
        pypi = PipPypi(mod, client=make_client(first, second, provide))

        assert await pypi.install('one', '1.0') is True
        assert ('GET', f'{PUBLIC_A}/one/') in first.requests
        assert provide.requests == []

    @pytest.mark.trio
    async def test_a_sentinel_in_the_provide_record_is_ignored(
            self, fs, probe, record_table, fake_compile):
        """A sentinel in the record of the provide index is no selection for
        the provide fetcher: it probes as usual and records the mirror that
        served the pin, so a consumer that does not know the sentinel keeps
        working."""
        site = probe.site_packages
        fs.create_dir(site)
        first = MockIndex('https://a.pack.example.com/alas/wheel')
        second = MockIndex('https://b.pack.example.com/alas/wheel')
        wheel = build_wheel('/w/httpx-0.28.1-py3-none-any.whl', name='httpx', version='0.28.1')
        first.register('httpx', '0.28.1', content=file_read_bytes(wheel))
        provide_mirrors = {'pack': {'a': first.base, 'b': second.base}}
        public = MockIndex(INDEX)
        mod = make_mod(fs, mirrors=INDEX, provide_mirrors=provide_mirrors)
        mirrors = Mirrors.from_input(provide_mirrors)
        table = record_table
        table.seed(
            scene='pypi', name=mod.entry.pypi_record_name_provide,
            digest=mirrors.digest, result=EXHAUSTED_RESULT)
        pypi = PipPypi(mod, client=make_client(public, first, second))

        assert await pypi.install('httpx', '0.28.1', provide=True) is True
        assert ('GET', f'{first.base}/httpx/index.html') in first.requests
        assert load_result(
            'pypi', mod.entry.pypi_record_name_provide, mirrors, table=table) == 'a'
        assert public.requests == []
