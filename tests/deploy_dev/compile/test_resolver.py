"""
Tests for the resolver of a compile (alasio/deploy_dev/compile/resolver.py).

The index is the mock of tests/deploy_dev/pypi_mock.py: every test states the
versions of the dependencies and their Requires-Dist, and the resolver decides.
"""
import httpx2
import pytest
import trio

from alasio.deploy.pip_download._link import parse_links
from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy.pip_download.pypi_file import PackageIndex, WheelNotFoundError
from alasio.deploy.simple_pip.pip_list import normalize_name
from alasio.deploy_dev.compile import CompileError, Index, RequirementSpec, Resolver
from alasio.deploy_dev.compile.resolver import PROJECT_ORIGIN, _State
from alasio.deploy_dev.metadata import (
    MODE_PEP658, DistributionMetadata, MetadataError, MetadataProvider, SourceCapabilities
)
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.compile.conftest import INDEX_URL, MOCK_INDEX_URL
from tests.deploy_dev.pypi_mock import MockIndex, make_sdist

pytestmark = [
    pytest.mark.parallel,
]

# A linux python 3.8 target, whatever runs the suite
TARGET = TargetPython(py_version_info=(3, 8, 20), platforms=['manylinux2014_x86_64'])


def root(name, specifier='', extras=()):
    """
    A requirement the project declares itself.

    Args:
        name (str): Distribution name
        specifier (str): PEP 440 constraint. Defaults to ''
        extras (Iterable[str]): Extras. Defaults to ()

    Returns:
        RequirementSpec: The requirement
    """
    return RequirementSpec(
        name=name, extras=tuple(extras), specifier=specifier, origin=PROJECT_ORIGIN)


def resolver_of(network, existing=None, resolution='highest', sources=None, target=TARGET,
                indexes=None):
    """
    A resolver over the mock network.

    Args:
        network (MockNetwork): The mock network
        existing (dict[str, str] | None): The pins of a previous lock
        resolution (str): 'highest' or 'lowest'
        sources (dict[str, str] | None): The index of a name the project names
        target (TargetPython): The interpreter to compile for
        indexes (list[Index] | None): The indexes, the primary first

    Returns:
        Resolver: The resolver
    """
    provider = MetadataProvider(client=network.client, concurrency=4)
    if indexes is None:
        indexes = [Index.of(INDEX_URL, primary=True)]
    return Resolver(
        provider, indexes, target, existing=existing, resolution=resolution, sources=sources)


class _FakeFlight:
    """
    One read of the fake provider in progress, the concurrent callers wait here.

    Attributes:
        done (trio.Event): Set when the read finished, success or not
        error (BaseException | None): What the read raised, None on success
    """

    __slots__ = ('done', 'error')

    def __init__(self):
        self.done = trio.Event()
        self.error = None


class FakeProvider:
    """
    A provider that answers from memory, one budget place per read.

    The pages and the metadata are built from a MockIndex and no request leaves
    the process. A read takes one place of a capacity limiter, the budget the
    real provider gives to its requests, and sleeps while it holds it, so a
    test can read the peak of the reads in flight and the reads they cost. The
    answers are cached and shared by concurrent callers like the real provider,
    so the counted reads are the reads the run pays for.

    Attributes:
        concurrency (int): Reads in flight, the budget of the provider
        delay (float): Seconds a read holds its place of the budget
        index (MockIndex): The index the pages and their links are built from
        peak (int): Most reads that were in flight at once
        page_reads (list[tuple[str, str]]): (name, source) of every page read
        metadata_reads (list[tuple[str, str, str]]): (name, version, source) of
            every metadata read
        capabilities (dict[str, SourceCapabilities]): The declarations of the
            sources, see capabilities_of()
    """

    def __init__(self, concurrency=4, delay=0.005):
        """
        Args:
            concurrency (int): Reads in flight. Defaults to 4
            delay (float): Seconds a read holds its place. Defaults to 0.005
        """
        self.concurrency = concurrency
        self.delay = delay
        self.index = MockIndex(INDEX_URL)
        self.peak = 0
        self.page_reads = []
        self.metadata_reads = []
        self.capabilities = {}
        self._in_flight = 0
        self._limiter = trio.CapacityLimiter(concurrency)
        self._requires = {}
        self._page_cache = {}
        self._metadata_cache = {}
        self._page_flights = {}
        self._metadata_flights = {}
        self._gates = {}
        self._releases = {}

    def add(self, name, version, requires=(), metadata='true'):
        """
        Register one version of a distribution.

        Args:
            name (str): Distribution name
            version (str): Version
            requires (Iterable[str]): Requires-Dist values. Defaults to ()
            metadata (str | None): Value of data-dist-info-metadata. Defaults
                to 'true', a metadata file the walk reads as a small file
        """
        self.index.add(name, version, requires=requires, metadata=metadata)
        self._requires[(normalize_name(name), version)] = list(requires)

    def bootstrap(self, sources):
        """
        Probe nothing: the fake has every source ready from memory.

        Args:
            sources (Iterable[str]): Base urls of the indexes

        Returns:
            bool: True, every source is ready
        """
        return True

    def capabilities_of(self, source):
        """
        Args:
            source (str): Base url of the index

        Returns:
            SourceCapabilities | None: The declaration of the source, None when
                the test declared none
        """
        return self.capabilities.get(source or INDEX_URL)

    def block_metadata(self, name, version, source=INDEX_URL):
        """
        Hold the metadata read of one version until an event is set.

        Args:
            name (str): Distribution name
            version (str): Version
            source (str): Base url of the index. Defaults to INDEX_URL

        Returns:
            trio.Event: The event the read waits for
        """
        event = trio.Event()
        self._gates[(normalize_name(name), version, source)] = event
        return event

    def release_after(self, name, version, event, source=INDEX_URL):
        """
        Set an event once the metadata of a version has been read.

        Args:
            name (str): Distribution name
            version (str): Version
            event (trio.Event): The event to set
            source (str): Base url of the index. Defaults to INDEX_URL
        """
        self._releases[(normalize_name(name), version, source)] = event

    async def page(self, name, source=''):
        """
        Read the page of a distribution, once per source.

        Args:
            name (str): Distribution name
            source (str): Base url of the index. Defaults to ''

        Returns:
            PackageIndex: The page of the distribution

        Raises:
            WheelNotFoundError: If the index has no page of the distribution
        """
        source = source or INDEX_URL
        return await self._once(
            self._page_cache, self._page_flights, (normalize_name(name), source),
            self._read_page, name, source)

    async def metadata(self, name, version, source=''):
        """
        Read the metadata of a version, once per source and version.

        Args:
            name (str): Distribution name
            version (str): Version of the distribution
            source (str): Base url of the index. Defaults to ''

        Returns:
            DistributionMetadata: The metadata of the version

        Raises:
            MetadataError: If the version is not registered
        """
        source = source or INDEX_URL
        key = (normalize_name(name), version, source)
        gate = self._gates.get(key)
        if gate is not None and key not in self._metadata_cache:
            await gate.wait()
        return await self._once(
            self._metadata_cache, self._metadata_flights, key,
            self._read_metadata, name, version, source)

    async def _once(self, cache, flights, key, read, *args):
        """
        Run one read per key, every concurrent caller shares its answer.

        Args:
            cache (dict): Answers already read
            flights (dict): Reads in progress
            key (tuple): Identity of the answer
            read (Callable): The coroutine function that reads the answer
            *args: Arguments of read

        Returns:
            Any: The answer of read
        """
        value = cache.get(key)
        if value is not None:
            return value
        flight = flights.get(key)
        if flight is not None:
            await flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return cache[key]
        flight = flights[key] = _FakeFlight()
        try:
            value = await read(*args)
        except BaseException as e:
            flight.error = e
            raise
        finally:
            flight.done.set()
        cache[key] = value
        return value

    async def _request(self, read, *args):
        """
        Run one request inside the budget of the provider.

        Args:
            read (Callable): Synchronous reader of the answer
            *args: Arguments of read

        Returns:
            Any: The answer of read
        """
        async with self._limiter:
            self._in_flight += 1
            self.peak = max(self.peak, self._in_flight)
            try:
                await trio.sleep(self.delay)
                return read(*args)
            finally:
                self._in_flight -= 1

    async def _read_page(self, name, source):
        """
        Args:
            name (str): Distribution name
            source (str): Base url of the index

        Returns:
            PackageIndex: The page of the distribution
        """
        return await self._request(self._page_of, name, source)

    def _page_of(self, name, source):
        """
        Args:
            name (str): Distribution name
            source (str): Base url of the index

        Returns:
            PackageIndex: The page of the distribution

        Raises:
            WheelNotFoundError: If the index has no page of the distribution
        """
        try:
            body, content_type = self.index.page(name)
        except KeyError:
            raise WheelNotFoundError(f'No index serves "{name}"') from None
        url = f'{source}/{normalize_name(name)}/'
        self.page_reads.append((normalize_name(name), source))
        return PackageIndex(url=url, body=body, links=parse_links(body, url, content_type))

    async def _read_metadata(self, name, version, source):
        """
        Args:
            name (str): Distribution name
            version (str): Version of the distribution
            source (str): Base url of the index

        Returns:
            DistributionMetadata: The metadata of the version
        """
        return await self._request(self._metadata_of, name, version, source)

    def _metadata_of(self, name, version, source):
        """
        Args:
            name (str): Distribution name
            version (str): Version of the distribution
            source (str): Base url of the index

        Returns:
            DistributionMetadata: The metadata of the version

        Raises:
            MetadataError: If the version is not registered
        """
        normalized = normalize_name(name)
        requires = self._requires.get((normalized, version))
        if requires is None:
            raise MetadataError(f'Cannot read the metadata of "{normalized}=={version}"')
        self.metadata_reads.append((normalized, version, source))
        event = self._releases.get((normalized, version, source))
        if event is not None:
            event.set()
        return DistributionMetadata(
            name=normalized, version=version, source=source,
            requires_dist=list(requires),
            origin=f'{source}/{normalized}/{normalized}-{version}-py3-none-any.whl',
            mode=MODE_PEP658)


class TestResolve:
    """The pins a resolver decides."""

    @pytest.mark.trio
    async def test_a_single_requirement(self, network):
        network.index().add('demo', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0'}
        assert resolution.sources == {'demo': INDEX_URL}
        assert resolution.parents == {'demo': (PROJECT_ORIGIN,)}

    @pytest.mark.trio
    async def test_the_highest_version_is_picked(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '1.2')
        index.add('demo', '1.1')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.2'}

    @pytest.mark.trio
    async def test_a_constraint_is_applied(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '2.0')

        resolution = await resolver_of(network).resolve([root('demo', '<2')])

        assert resolution.pins == {'demo': '1.0'}

    @pytest.mark.trio
    async def test_the_lowest_version_is_picked(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '1.2')

        resolution = await resolver_of(network, resolution='lowest').resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0'}

    @pytest.mark.trio
    async def test_the_existing_pin_is_preferred(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '1.2')

        resolution = await resolver_of(network, existing={'demo': '1.0'}).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0'}

    @pytest.mark.trio
    async def test_the_existing_pin_is_dropped_when_it_does_not_satisfy(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '1.2')

        resolution = await resolver_of(
            network, existing={'demo': '1.0'}).resolve([root('demo', '>=1.2')])

        assert resolution.pins == {'demo': '1.2'}

    @pytest.mark.trio
    async def test_a_prerelease_is_only_picked_when_it_is_named(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '2.0rc1')

        resolution = await resolver_of(network).resolve([root('demo')])
        assert resolution.pins == {'demo': '1.0'}

        resolution = await resolver_of(network).resolve([root('demo', '>=2.0rc1')])
        assert resolution.pins == {'demo': '2.0rc1'}


class TestDependencies:
    """The closure the resolver walks."""

    @pytest.mark.trio
    async def test_a_dependency_chain(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['middle>=1'])
        index.add('middle', '1.5', requires=['leaf'])
        index.add('leaf', '3.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0', 'middle': '1.5', 'leaf': '3.0'}
        assert resolution.parents['middle'] == ('demo',)
        assert resolution.parents['leaf'] == ('middle',)

    @pytest.mark.trio
    async def test_a_name_two_parents_ask_for(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['shared'])
        index.add('other', '1.0', requires=['shared'])
        index.add('shared', '2.0')

        resolution = await resolver_of(network).resolve([root('demo'), root('other')])

        assert resolution.parents['shared'] == ('demo', 'other')

    @pytest.mark.trio
    async def test_the_constraints_of_two_parents_are_intersected(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['shared<2'])
        index.add('other', '1.0', requires=['shared>=1.5'])
        index.add('shared', '1.0')
        index.add('shared', '1.9')
        index.add('shared', '2.5')

        resolution = await resolver_of(network).resolve([root('demo'), root('other')])

        assert resolution.pins['shared'] == '1.9'

    @pytest.mark.trio
    async def test_the_extras_of_a_requirement_are_expanded(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['http2; extra == "http2"'])
        index.add('http2', '1.0')

        resolution = await resolver_of(network).resolve([root('demo', extras=['http2'])])

        assert set(resolution.pins) == {'demo', 'http2'}
        assert resolution.extras['demo'] == ('http2',)

    @pytest.mark.trio
    async def test_a_dependency_of_an_extra_that_was_not_asked_for(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['http2; extra == "http2"'])
        index.add('http2', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert set(resolution.pins) == {'demo'}

    @pytest.mark.trio
    async def test_a_dependency_of_another_platform(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['winonly; sys_platform == "cygwin"'])
        index.add('winonly', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert set(resolution.pins) == {'demo'}


class TestBacktracking:
    """The choices the resolver takes back when a constraint fails."""

    @pytest.mark.trio
    async def test_a_transitive_constraint_takes_back_the_version(self, network):
        """The newest demo conflicts with what other requires, an older one does not."""
        index = network.index()
        index.add('demo', '2.0', requires=['shared>=2'])
        index.add('demo', '1.0', requires=['shared<2'])
        index.add('other', '1.0', requires=['shared<2'])
        index.add('shared', '1.0')
        index.add('shared', '2.0')

        resolution = await resolver_of(network).resolve([root('demo'), root('other')])

        assert resolution.pins['demo'] == '1.0'
        assert resolution.pins['shared'] == '1.0'

    @pytest.mark.trio
    async def test_a_version_whose_metadata_cannot_be_read_is_skipped(self, network):
        index = network.index()
        index.add('demo', '2.0', content=b'not a wheel')
        index.add('demo', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0'}

    @pytest.mark.trio
    async def test_a_constraint_that_no_version_satisfies(self, network):
        index = network.index()
        index.add('demo', '1.0')

        with pytest.raises(CompileError, match='No version of "demo" matches ">=2"'):
            await resolver_of(network).resolve([root('demo', '>=2')])

    @pytest.mark.trio
    async def test_the_chain_of_a_conflict_is_reported(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['shared>=5'])
        index.add('shared', '1.0')

        with pytest.raises(CompileError) as info:
            await resolver_of(network).resolve([root('demo')])

        message = str(info.value)
        assert 'No version of "shared" matches ">=5"' in message
        assert 'required by: demo -> shared>=5' in message
        assert 'candidates: 1.0' in message

    @pytest.mark.trio
    async def test_a_distribution_no_index_serves(self, network):
        with pytest.raises(CompileError, match='No version of "missing"'):
            await resolver_of(network).resolve([root('missing')])

    @pytest.mark.trio
    async def test_a_version_that_only_has_an_sdist(self, network):
        """A version that publishes no wheel: pip builds the sdist, so it is a candidate."""
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0.tar.gz',
                  content=make_sdist('demo', '1.0', ['leaf']))
        index.add('leaf', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0', 'leaf': '1.0'}

    @pytest.mark.trio
    async def test_an_sdist_with_a_conditioned_extra_in_the_egg_info_record(self, network):
        index = network.index()
        index.add(
            'demo', '1.0', filename='demo-1.0.tar.gz',
            content=make_sdist(
                'demo', '1.0', metadata_version='1.1',
                requires_txt='[test:python_version < "3.9"]\nleaf\n'))
        index.add('leaf', '1.0')

        resolution = await resolver_of(network).resolve([root('demo', extras=['test'])])

        assert resolution.pins == {'demo': '1.0', 'leaf': '1.0'}

    @pytest.mark.trio
    async def test_an_sdist_that_declares_no_dependency(self, network):
        """A legacy sdist whose dependencies are only known to the build fails."""
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0.tar.gz',
                  content=make_sdist('demo', '1.0', metadata_version='1.1'))

        with pytest.raises(CompileError) as info:
            await resolver_of(network).resolve([root('demo')])

        message = str(info.value)
        assert 'declares no static dependency metadata' in message
        assert 'source distribution only: 1.0' in message

    @pytest.mark.trio
    async def test_the_search_is_bounded(self, network):
        """A conflict that needs a backtrack the budget does not allow fails cleanly."""
        index = network.index()
        index.add('demo', '2.0', requires=['shared>=2'])
        index.add('demo', '1.0', requires=['shared<2'])
        index.add('other', '1.0', requires=['shared<2'])
        index.add('shared', '1.0')
        index.add('shared', '2.0')
        provider = MetadataProvider(client=network.client, concurrency=4)
        resolver = Resolver(
            provider, [Index.of(INDEX_URL, primary=True)], TARGET, max_backtracks=0)

        with pytest.raises(CompileError, match='backtracking steps were spent'):
            await resolver.resolve([root('demo'), root('other')])


class TestFailures:
    """A failure that is not a property of a version fails the run."""

    @pytest.mark.trio
    async def test_a_file_that_fails_is_a_compile_error(self, network):
        """The 500 of a file is the run failing, not a version to skip."""
        index = network.index()
        index.add('demo', '1.0')
        index.fail_files = True

        with pytest.raises(CompileError, match='Cannot read "demo==1.0"'):
            await resolver_of(network).resolve([root('demo')])


class TestSpeculation:
    """The walk that reads ahead of the decisions."""

    @pytest.mark.trio
    async def test_a_failed_speculation_does_not_fail_the_run(self, network):
        """A version the resolution never takes has no right to break the compile."""
        index = network.index()
        # two parents, one asks for any version of shared, the other for <2:
        # the walk may guess 3.0 from the first one, whose metadata is broken
        index.add('demo', '1.0', requires=['shared'])
        index.add('other', '1.0', requires=['shared<2'])
        index.add('shared', '3.0', content=b'not a wheel')
        index.add('shared', '1.0')

        resolution = await resolver_of(network).resolve([root('demo'), root('other')])

        assert resolution.pins['shared'] == '1.0'

    @pytest.mark.trio
    async def test_the_walk_follows_the_chain(self, network):
        """The walk of a name reads that version and walks its dependencies."""
        index = network.index()
        index.add('demo', '1.0', requires=['middle'])
        index.add('middle', '1.0', requires=['leaf'])
        index.add('leaf', '1.0')
        resolver = resolver_of(network)
        resolver._state = _State([root('demo')])

        # the walk of resolve(), run to its end: a nursery waits for every task
        # it started, so the chain is walked before the assertion
        async with trio.open_nursery() as walk:
            resolver._spec_nursery = walk
            resolver._speculate('demo', (root('demo'),))

        assert {name for name, _ in resolver._speculated} == {'demo', 'middle', 'leaf'}

    @pytest.mark.trio
    async def test_the_walk_is_started_for_every_discovered_name(self, network):
        """A name the search discovers is walked, not only the roots."""
        index = network.index()
        index.add('demo', '1.0', requires=['middle'])
        index.add('middle', '1.0', requires=['leaf'])
        index.add('leaf', '1.0')
        resolver = resolver_of(network)

        await resolver.resolve([root('demo')])

        # whether a walk finishes before the search does depends on the
        # scheduler, whether it is started does not
        assert {'demo', 'middle', 'leaf'} <= resolver._speculating

    @pytest.mark.trio
    async def test_the_walk_stops_when_the_search_is_over(self, network, monkeypatch):
        """The answer is returned without waiting for a walk that never ends."""
        index = network.index()
        index.add('demo', '1.0')

        async def hang(self, name, specs):
            # a walk that never answers: the search must not be held back by it
            await trio.sleep_forever()

        monkeypatch.setattr(Resolver, '_speculate_one', hang)

        with trio.fail_after(5):
            resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0'}

    @pytest.mark.trio
    async def test_the_walk_reads_one_version_per_name(self):
        """The walk reads the version its guess picks, not every version of the name."""
        provider = FakeProvider(concurrency=4, delay=0)
        provider.add('demo', '1.0', requires=['shared<2'])
        provider.add('demo', '2.0', requires=['shared>=2'])
        provider.add('shared', '1.0')
        provider.add('shared', '2.0')
        resolver = Resolver(provider, [Index.of(INDEX_URL, primary=True)], TARGET)
        resolver._state = _State([root('demo')])

        # the walk of resolve(), run to its end: a nursery waits for every task
        # it started, so the chain is walked before the assertion
        async with trio.open_nursery() as walk:
            resolver._spec_nursery = walk
            resolver._speculate('demo', (root('demo'),))

        assert resolver._speculated == {('demo', '2.0'), ('shared', '2.0')}
        assert provider.page_reads == [('demo', INDEX_URL), ('shared', INDEX_URL)]
        assert provider.metadata_reads == [
            ('demo', '2.0', INDEX_URL), ('shared', '2.0', INDEX_URL)]

    @pytest.mark.trio
    async def test_a_wrong_guess_costs_one_metadata_read(self):
        """A guess a later constraint drops costs one version read, not a walk of its graph."""
        provider = FakeProvider(concurrency=4, delay=0)
        provider.add('demo', '1.0', requires=['shared'])
        provider.add('other', '1.0', requires=['shared<2'])
        provider.add('shared', '3.0')
        provider.add('shared', '1.0')
        blocked = provider.block_metadata('other', '1.0')
        provider.release_after('shared', '3.0', blocked)
        resolver = Resolver(provider, [Index.of(INDEX_URL, primary=True)], TARGET)

        # the walk of the demo root guesses shared 3.0 before the gate lets the
        # constraint of the other root into the state, and that read is what
        # releases the constraint: the walk is what reads ahead
        with trio.fail_after(5):
            resolution = await resolver.resolve([root('demo'), root('other')])

        assert resolution.pins == {'demo': '1.0', 'other': '1.0', 'shared': '1.0'}
        assert sorted(provider.page_reads) == [
            ('demo', INDEX_URL), ('other', INDEX_URL), ('shared', INDEX_URL)]
        pinned = {(name, version, INDEX_URL) for name, version in resolution.pins.items()}
        assert sorted(provider.metadata_reads) == sorted(
            pinned | {('shared', '3.0', INDEX_URL)})

    @pytest.mark.trio
    async def test_the_walk_skips_a_metadata_that_is_a_whole_file(self):
        """A source known to serve no range and no metadata file is not read ahead."""
        provider = FakeProvider(concurrency=4, delay=0)
        provider.add('demo', '1.0', metadata=None)
        provider.capabilities[INDEX_URL] = SourceCapabilities.known(
            range_served=False, suffix_served=False)
        resolver = Resolver(provider, [Index.of(INDEX_URL, primary=True)], TARGET)
        resolver._state = _State([root('demo')])

        async with trio.open_nursery() as walk:
            resolver._spec_nursery = walk
            resolver._speculate('demo', (root('demo'),))

        assert provider.page_reads == [('demo', INDEX_URL)]
        assert provider.metadata_reads == []
        assert resolver._speculated == set()


class TestRequestBudget:
    """The budget of the provider bounds the pages and the metadata of a run."""

    @pytest.mark.trio
    async def test_the_reads_in_flight_stay_within_the_budget(self):
        """The resolver fills the budget and never keeps more reads in flight."""
        concurrency = 4
        provider = FakeProvider(concurrency=concurrency, delay=0.005)
        names = [f'demo{position}' for position in range(12)]
        leaves = [f'leaf{position}' for position in range(12)]
        for name, leaf in zip(names, leaves):
            provider.add(name, '1.0', requires=[leaf])
            provider.add(leaf, '1.0')
        resolver = Resolver(provider, [Index.of(INDEX_URL, primary=True)], TARGET)

        resolution = await resolver.resolve([root(name) for name in names])

        assert resolution.pins == {
            **{name: '1.0' for name in names},
            **{leaf: '1.0' for leaf in leaves},
        }
        assert provider.peak == concurrency
        assert provider.peak <= concurrency
        assert sorted(provider.page_reads) == sorted(
            [(name, INDEX_URL) for name in names + leaves])
        assert sorted(provider.metadata_reads) == sorted(
            [(name, '1.0', INDEX_URL) for name in names + leaves])

    @pytest.mark.trio
    async def test_the_http_requests_stay_within_the_provider_budget(self, network):
        """The provider limiter bounds the pages and the metadata in flight."""
        concurrency = 3
        index = network.index()
        names = [f'demo{position}' for position in range(8)]
        leaves = [f'leaf{position}' for position in range(8)]
        for name, leaf in zip(names, leaves):
            index.add(name, '1.0', requires=[leaf], metadata='true')
            index.add(leaf, '1.0', metadata='true')
        in_flight = 0
        peak = 0

        async def handler(request):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            try:
                await trio.sleep(0.005)
                return network.handler(request)
            finally:
                in_flight -= 1

        client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        try:
            provider = MetadataProvider(client=client, concurrency=concurrency)
            resolver = Resolver(provider, [Index.of(INDEX_URL, primary=True)], TARGET)
            resolution = await resolver.resolve([root(name) for name in names])
        finally:
            await client.aclose()

        assert resolution.pins == {
            **{name: '1.0' for name in names},
            **{leaf: '1.0' for leaf in leaves},
        }
        assert peak == concurrency
        assert peak <= concurrency
        page_requests = [url for url in network.requests if url.endswith('/')]
        metadata_requests = [url for url in network.requests if url.endswith('.metadata')]
        assert len(page_requests) == len(set(page_requests)) == len(names + leaves)
        assert len(metadata_requests) == len(set(metadata_requests)) == len(names + leaves)


class TestTheCostOfAGuess:
    """What the walk refuses to read ahead, see Resolver._reads_a_small_file."""

    @pytest.mark.trio
    async def test_a_metadata_file_is_a_small_read(self, network):
        """A wheel with a PEP 658 file is one small request."""
        index = network.index()
        index.add('demo', '1.0', metadata='true')
        resolver = resolver_of(network)
        await resolver._read_pages('demo')
        candidate = resolver._versions_of('demo')[0]

        assert resolver._reads_a_small_file('demo', candidate) is True

    @pytest.mark.trio
    async def test_a_source_without_range_reads_the_whole_file(self, network):
        """A source known to serve no range answers the read with the whole wheel."""
        index = network.index()
        index.add('demo', '1.0')
        index.range_supported = False
        index.serve_metadata = False
        resolver = resolver_of(network)
        await resolver._read_pages('demo')
        candidate = resolver._versions_of('demo')[0]
        # the read that teaches the run what the source serves
        await resolver.provider.metadata('demo', '1.0', candidate.source)

        assert resolver._reads_a_small_file('demo', candidate) is False

    @pytest.mark.trio
    async def test_a_source_nobody_asked_is_read_as_cheap(self, network):
        """An unprobed source is tried, the rule of uv: only a proven refusal skips."""
        index = network.index()
        index.add('demo', '1.0')
        index.range_supported = False
        index.serve_metadata = False
        resolver = resolver_of(network)
        await resolver._read_pages('demo')
        candidate = resolver._versions_of('demo')[0]

        assert resolver._reads_a_small_file('demo', candidate) is True

    @pytest.mark.trio
    async def test_a_version_without_a_wheel_reads_its_archive(self, network):
        """A source only version is a whole archive, whatever the source serves."""
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0.tar.gz',
                  content=make_sdist('demo', '1.0'))
        resolver = resolver_of(network)
        await resolver._read_pages('demo')
        candidate = resolver._versions_of('demo')[0]

        assert resolver._reads_a_small_file('demo', candidate) is False


class TestIndexes:
    """The index a pin is read from."""

    @pytest.mark.trio
    async def test_an_extra_index_serves_a_version_both_publish(self, network):
        """The extra index is preferred: it is the one the project declares."""
        network.index(INDEX_URL).add('demo', '1.0')
        network.index(MOCK_INDEX_URL).add('demo', '1.0')

        resolution = await resolver_of(network, indexes=[
            Index.of(INDEX_URL, primary=True), Index.of(MOCK_INDEX_URL),
        ]).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0'}
        assert resolution.sources == {'demo': MOCK_INDEX_URL}

    @pytest.mark.trio
    async def test_the_primary_index_serves_what_the_extra_one_lacks(self, network):
        network.index(INDEX_URL).add('demo', '1.0')
        network.index(MOCK_INDEX_URL).add('other', '2.0')

        resolution = await resolver_of(network, indexes=[
            Index.of(INDEX_URL, primary=True), Index.of(MOCK_INDEX_URL),
        ]).resolve([root('demo'), root('other')])

        assert resolution.sources == {'demo': INDEX_URL, 'other': MOCK_INDEX_URL}

    @pytest.mark.trio
    async def test_the_highest_version_wins_over_the_preference(self, network):
        """The versions are compared across the indexes, then the source is chosen."""
        network.index(INDEX_URL).add('demo', '2.0')
        network.index(MOCK_INDEX_URL).add('demo', '1.0')

        resolution = await resolver_of(network, indexes=[
            Index.of(INDEX_URL, primary=True), Index.of(MOCK_INDEX_URL),
        ]).resolve([root('demo')])

        assert resolution.pins == {'demo': '2.0'}
        assert resolution.sources == {'demo': INDEX_URL}

    @pytest.mark.trio
    async def test_the_second_index_supplies_the_interpreter(self, network):
        network.index(INDEX_URL).add(
            'demo', '2.0', filename='demo-2.0-cp311-cp311-manylinux2014_x86_64.whl')
        network.index(MOCK_INDEX_URL).add('demo', '2.0')
        network.index(INDEX_URL).add('demo', '1.0')

        resolution = await resolver_of(network, indexes=[
            Index.of(INDEX_URL, primary=True), Index.of(MOCK_INDEX_URL),
        ]).resolve([root('demo')])

        assert resolution.pins == {'demo': '2.0'}
        assert resolution.sources == {'demo': MOCK_INDEX_URL}

    @pytest.mark.trio
    async def test_a_named_source_is_the_only_one_read(self, network):
        network.index(INDEX_URL).add('demo', '1.0')
        network.index(MOCK_INDEX_URL).add('demo', '0.9')

        resolution = await resolver_of(
            network,
            indexes=[Index.of(INDEX_URL, primary=True), Index.of(MOCK_INDEX_URL)],
            sources={'demo': MOCK_INDEX_URL},
        ).resolve([root('demo')])

        assert resolution.pins == {'demo': '0.9'}
        assert resolution.sources == {'demo': MOCK_INDEX_URL}

    @pytest.mark.trio
    async def test_a_page_is_read_once(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['shared', 'other'])
        index.add('shared', '1.0')
        index.add('other', '1.0', requires=['shared'])

        await resolver_of(network).resolve([root('demo')])

        pages = [url for url in network.requests if url.endswith('/')]
        assert len(pages) == len(set(pages))


class TestForkMarkers:
    """The system markers of the pins, and the forks of the compile."""

    @pytest.mark.trio
    async def test_a_dependency_of_one_system_carries_its_marker(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['colorama; sys_platform == "win32"'])
        index.add('colorama', '0.4.6')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0', 'colorama': '0.4.6'}
        assert resolution.markers == {
            'demo': '', 'colorama': 'sys_platform == "win32"'}

    @pytest.mark.trio
    async def test_a_dependency_of_every_system_has_no_marker(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=[
            'colorama; sys_platform != "emscripten"',
            'cffi; implementation_name != "pypy" and os_name == "nt"',
        ])
        index.add('colorama', '0.4.6')
        index.add('cffi', '2.1.1')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.markers == {
            'demo': '', 'colorama': '', 'cffi': 'os_name == "nt"'}

    @pytest.mark.trio
    async def test_the_condition_of_a_parent_applies_to_its_children(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['winlib; os_name == "nt"'])
        index.add('winlib', '1.0', requires=['cffi'])
        index.add('cffi', '2.1.1')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0', 'winlib': '1.0', 'cffi': '2.1.1'}
        assert resolution.markers == {
            'demo': '', 'winlib': 'os_name == "nt"', 'cffi': 'os_name == "nt"'}

    @pytest.mark.trio
    async def test_the_conditions_of_two_parents_are_disjoined(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['a', 'b'])
        index.add('a', '1.0', requires=['shared; sys_platform == "win32"'])
        index.add('b', '1.0', requires=['shared; sys_platform == "darwin"'])
        index.add('shared', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.markers['shared'] == (
            'sys_platform == "darwin" or sys_platform == "win32"')

    @pytest.mark.trio
    async def test_an_unconditional_requirement_drops_the_marker(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['a', 'b'])
        index.add('a', '1.0', requires=['shared; sys_platform == "win32"'])
        index.add('b', '1.0', requires=['shared'])
        index.add('shared', '1.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.markers['shared'] == ''

    @pytest.mark.trio
    async def test_a_marker_of_the_python_version_is_evaluated(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['tomli; python_version < "3.11"'])
        index.add('tomli', '2.0')

        resolution = await resolver_of(network).resolve([root('demo')])
        assert resolution.pins == {'demo': '1.0', 'tomli': '2.0'}
        assert resolution.markers == {'demo': '', 'tomli': ''}

        target = TargetPython(py_version_info=(3, 12, 3))
        resolution = await resolver_of(network, target=target).resolve([root('demo')])
        assert resolution.pins == {'demo': '1.0'}

    @pytest.mark.trio
    async def test_a_dependency_no_version_installs_on_every_system(self, network):
        """The pin serves every fork: a Windows-only wheel is not a pin for all."""
        index = network.index()
        index.add('demo', '1.0', requires=['cffi'])
        index.add('cffi', '2.0', filename='cffi-2.0-cp38-cp38-win_amd64.whl')

        with pytest.raises(CompileError, match='installable on every required system'):
            await resolver_of(network).resolve([root('demo')])

    @pytest.mark.trio
    async def test_a_windows_dependency_with_a_windows_wheel(self, network):
        """A dependency needed on one system only is served by its wheel there."""
        index = network.index()
        index.add(
            'demo', '1.0',
            requires=['cffi; sys_platform == "win32" and platform_machine == "ARM64"'])
        index.add('cffi', '2.0', filename='cffi-2.0-cp38-cp38-win_arm64.whl')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0', 'cffi': '2.0'}
        assert resolution.markers['cffi'] == (
            'sys_platform == "win32" and platform_machine == "ARM64"')

    @pytest.mark.trio
    async def test_one_version_serves_the_forks_with_their_platform_wheels(self, network):
        index = network.index()
        index.add(
            'demo', '1.0',
            requires=['compiled; sys_platform == "win32" or sys_platform == "linux"'])
        for filename in (
            'compiled-1.0-cp38-cp38-win_amd64.whl',
            'compiled-1.0-cp38-cp38-win_arm64.whl',
            'compiled-1.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'compiled-1.0-cp38-cp38-manylinux_2_17_aarch64.whl',
        ):
            index.add('compiled', '1.0', filename=filename)

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins == {'demo': '1.0', 'compiled': '1.0'}
        assert resolution.markers['compiled'] == (
            'sys_platform == "win32" or sys_platform == "linux"')

    @pytest.mark.trio
    async def test_constraints_of_two_systems_with_no_common_version(self, network):
        """One version per name: Windows and Linux cannot take two versions."""
        index = network.index()
        index.add('demo', '1.0', requires=[
            'shared<2; sys_platform == "win32"',
            'shared>=2; sys_platform == "linux"',
        ])
        index.add('shared', '1.0')
        index.add('shared', '2.0')

        with pytest.raises(CompileError, match='No version of "shared"'):
            await resolver_of(network).resolve([root('demo')])

    @pytest.mark.trio
    async def test_constraints_of_two_systems_with_a_common_version(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=[
            'shared>=1; sys_platform == "win32"',
            'shared<2; sys_platform == "linux"',
        ])
        index.add('shared', '1.0')
        index.add('shared', '1.5')
        index.add('shared', '2.0')

        resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins['shared'] == '1.5'
        assert resolution.markers['shared'] == (
            'sys_platform == "linux" or sys_platform == "win32"')

    @pytest.mark.trio
    async def test_a_platform_wheel_added_by_a_later_parent_is_checked(self, network):
        """The pinned version has to install on the forks a later requirement adds."""
        index = network.index()
        index.add('demo', '1.0', requires=['a', 'b'])
        index.add('a', '1.0', requires=['cffi; platform_machine == "ARM64"'])
        index.add('b', '1.0', requires=['cffi'])
        index.add('cffi', '2.0', filename='cffi-2.0-cp38-cp38-win_arm64.whl')

        with pytest.raises(CompileError, match='installable on every required system'):
            await resolver_of(network).resolve([root('demo')])

    @pytest.mark.trio
    async def test_a_lower_version_selected_for_missing_wheels_is_reported(self, network):
        """A newer version without a wheel of a required fork warns of the downgrade."""
        index = network.index()
        index.add('demo', '1.0', requires=['compiled'])
        index.add(
            'compiled', '2.0',
            filename='compiled-2.0-cp38-cp38-manylinux_2_17_x86_64.whl')
        index.add('compiled', '1.0')

        with logger.mock_capture_writer() as capture:
            resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins['compiled'] == '1.0'
        assert capture.concat() == f"""\
INFO | Download index page: "{INDEX_URL}/demo/"
INFO | Download index page: "{INDEX_URL}/compiled/"
WARNING | Skipping "compiled==2.0": not installable on every required system (missing darwin_arm64, darwin_x64, linux_arm64, windows_arm64, windows_x64); selecting "compiled==1.0"
"""

    @pytest.mark.trio
    async def test_a_skipped_version_below_the_chosen_is_not_reported(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['compiled'])
        index.add('compiled', '2.0')
        index.add(
            'compiled', '1.0',
            filename='compiled-1.0-cp38-cp38-manylinux_2_17_x86_64.whl')

        with logger.mock_capture_writer() as capture:
            resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins['compiled'] == '2.0'
        assert capture.concat() == f"""\
INFO | Download index page: "{INDEX_URL}/demo/"
INFO | Download index page: "{INDEX_URL}/compiled/"
"""

    @pytest.mark.trio
    async def test_a_dependency_of_one_system_is_checked_against_its_forks(self, network):
        """A Windows-only dependency does not require a Linux wheel."""
        index = network.index()
        index.add(
            'demo', '1.0',
            requires=['compiled; sys_platform == "win32" and platform_machine == "AMD64"'])
        index.add(
            'compiled', '2.0',
            filename='compiled-2.0-cp38-cp38-win_amd64.whl')
        index.add('compiled', '1.0')

        with logger.mock_capture_writer() as capture:
            resolution = await resolver_of(network).resolve([root('demo')])

        assert resolution.pins['compiled'] == '2.0'
        assert capture.concat() == f"""\
INFO | Download index page: "{INDEX_URL}/demo/"
INFO | Download index page: "{INDEX_URL}/compiled/"
"""

    @pytest.mark.trio
    async def test_a_skipped_lowest_version_is_reported_for_lowest_resolution(self, network):
        index = network.index()
        index.add('demo', '1.0', requires=['compiled'])
        index.add(
            'compiled', '1.0',
            filename='compiled-1.0-cp38-cp38-manylinux_2_17_x86_64.whl')
        index.add('compiled', '2.0')

        with logger.mock_capture_writer() as capture:
            resolution = await resolver_of(network, resolution='lowest').resolve([root('demo')])

        assert resolution.pins['compiled'] == '2.0'
        assert capture.concat() == f"""\
INFO | Download index page: "{INDEX_URL}/demo/"
INFO | Download index page: "{INDEX_URL}/compiled/"
WARNING | Skipping "compiled==1.0": not installable on every required system (missing darwin_arm64, darwin_x64, linux_arm64, windows_arm64, windows_x64); selecting "compiled==2.0"
"""
