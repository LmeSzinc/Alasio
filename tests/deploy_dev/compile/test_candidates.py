"""
Tests for the versions a compile may pick
(alasio/deploy_dev/compile/candidates.py).
"""
import pytest

from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy_dev.compile import Candidate, Forks, Index, versions_of
from alasio.deploy_dev.compile.candidates import sdist_versions_of
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.compile.conftest import INDEX_URL, MOCK_INDEX_URL

pytestmark = [
    pytest.mark.parallel,
]

# A linux python 3.8 target, whatever runs the suite
TARGET = TargetPython(py_version_info=(3, 8, 20), platforms=['manylinux2014_x86_64'])

# The target as one fork: the single-platform rules the tests below check
TARGETS = {'linux_x64': TARGET}

# The target as the six forks of a compile
FORK_TARGETS = Forks.targets(TargetPython(py_version_info=(3, 8, 20)))


def pages_of(network, name, *bases):
    """
    The pages of a name, in the order of the given bases.

    Args:
        network (MockNetwork): The mock network
        name (str): Distribution name
        *bases (str): Base urls, the primary first

    Returns:
        list[tuple[Index, PackageIndex]]: The pages
    """
    out = []
    for position, base in enumerate(bases):
        index = Index.of(base, primary=position == 0)
        out.append((index, _page_of(network, base, name)))
    return out


def _page_of(network, base, name):
    """
    The page of a name, parsed from the mock index.

    Args:
        network (MockNetwork): The mock network
        base (str): Base url of the index
        name (str): Distribution name

    Returns:
        PackageIndex: The page
    """
    from packaging.utils import canonicalize_name

    from alasio.deploy.pip_download._link import parse_links
    from alasio.deploy.pip_download.pypi_file import PackageIndex

    index = network.index(base)
    url = f'{base}/{canonicalize_name(name)}/'
    try:
        body, content_type = index.page(name)
    except KeyError:
        # an index that does not serve the distribution, which the resolver
        # drops from the pages of the name
        body, content_type = b'', 'text/html'
    return PackageIndex(url, body, parse_links(body, url, content_type))


class TestVersionsOf:
    """The versions of a distribution, grouped from its files."""

    def test_the_highest_version_is_the_first(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '1.2')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.2', '1.1', '1.0']

    def test_a_version_without_a_wheel_is_an_sdist_candidate(self, network):
        """A version that only publishes an sdist is installable: pip builds it."""
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '2.0', filename='demo-2.0.tar.gz')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [(candidate.version, candidate.sdist) for candidate in candidates] == [
            ('2.0', True), ('1.0', False)]
        assert candidates[0].wheels == ()
        assert sdist_versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL)) == {'2.0'}

    def test_a_wheel_of_another_platform_is_not_a_candidate(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.1']

    def test_a_wheel_of_another_interpreter_is_not_a_candidate(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp311-cp311-manylinux2014_x86_64.whl')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.1']

    def test_a_requires_python_the_target_does_not_satisfy(self, network):
        index = network.index()
        index.add('demo', '1.0', requires_python='>=3.9')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.1']

    def test_a_yanked_version_is_not_a_candidate(self, network):
        index = network.index()
        index.add('demo', '1.0', yanked='broken')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.1']

    def test_a_yanked_sdist_is_not_a_candidate(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0.tar.gz', yanked='broken')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.1']

    def test_a_version_whose_files_are_all_yanked_is_not_a_candidate(self, network):
        index = network.index()
        index.add('demo', '1.0', yanked='broken')
        index.add('demo', '1.0', filename='demo-1.0.tar.gz', yanked='broken')
        index.add('demo', '1.1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.1']

    def test_a_non_yanked_sdist_serves_a_version_with_only_yanked_wheels(self, network):
        """PEP 592: the version is not all yanked while its sdist is not."""
        index = network.index()
        index.add('demo', '1.0', yanked='broken')
        index.add('demo', '1.0', filename='demo-1.0.tar.gz')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [
            (candidate.version, candidate.sdist, candidate.wheels)
            for candidate in candidates
        ] == [('1.0', True, ())]

    def test_a_yanked_wheel_is_not_a_file_of_the_candidate(self, network):
        """The yanked pure wheel is skipped, the platform wheel is not pure."""
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-py3-none-any.whl', yanked='broken')
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-manylinux2014_x86_64.whl')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert candidates[0].wheels == ('demo-1.0-cp38-cp38-manylinux2014_x86_64.whl',)
        assert candidates[0].pure is False

    def test_a_yanked_wheel_of_the_first_index_is_served_by_the_second(self, network):
        network.index(INDEX_URL).add('demo', '1.0', yanked='broken')
        network.index(MOCK_INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL, MOCK_INDEX_URL), TARGETS)

        assert candidates[0].source == MOCK_INDEX_URL
        assert candidates[0].sdist is False

    def test_the_pure_wheel_is_the_first_file(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-manylinux2014_x86_64.whl')
        index.add('demo', '1.0', filename='demo-1.0-py3-none-any.whl')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert candidates[0].wheels[0] == 'demo-1.0-py3-none-any.whl'
        assert candidates[0].pure is True

    def test_a_compiled_only_version_is_not_pure(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-manylinux2014_x86_64.whl')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert candidates[0].pure is False

    def test_the_first_index_serves_a_version(self, network):
        """A version both indexes publish is served by the first one."""
        network.index(INDEX_URL).add('demo', '1.0')
        network.index(MOCK_INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL, MOCK_INDEX_URL), TARGETS)

        assert candidates[0].source == INDEX_URL

    def test_the_second_index_supplies_what_the_first_cannot(self, network):
        """A version the first index only publishes for another python."""
        network.index(INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp311-cp311-manylinux2014_x86_64.whl')
        network.index(MOCK_INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL, MOCK_INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.0']
        assert candidates[0].source == MOCK_INDEX_URL

    def test_a_distribution_the_index_does_not_serve(self, network):
        assert versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS) == []

    def test_a_version_that_is_not_pep440(self, network):
        index = network.index()
        index.add('demo', 'not-a-version')

        assert versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS) == []

    def test_equivalent_version_spellings_are_one_candidate(self, network):
        """1.0 and 1.0.0 are the same PEP 440 version: the candidate is listed once."""
        index = network.index()
        index.add('demo', '1.0')
        index.add('demo', '1.0.0')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [(candidate.version, candidate.wheels) for candidate in candidates] == [
            ('1.0', ('demo-1.0-py3-none-any.whl',))]

    def test_a_wheel_beats_an_sdist_of_an_equivalent_version(self, network):
        """The wheel of 1.0.0 serves the version 1.0, the sdist is not a candidate apart."""
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0.tar.gz')
        index.add('demo', '1.0.0')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [
            (candidate.version, candidate.sdist, candidate.wheels) for candidate in candidates
        ] == [('1.0.0', False, ('demo-1.0.0-py3-none-any.whl',))]

    def test_the_earlier_index_serves_an_equivalent_version(self, network):
        """The spelling of the earlier index serves the version, not the later one."""
        network.index(MOCK_INDEX_URL).add('demo', '1.0.0')
        network.index(INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', MOCK_INDEX_URL, INDEX_URL), TARGETS)

        assert [(candidate.version, candidate.source) for candidate in candidates] == [
            ('1.0.0', MOCK_INDEX_URL)]

    def test_a_file_of_another_distribution_is_ignored(self, network):
        index = network.index()
        index.add('demo', '1.0')
        index.add('other', '1.0')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.0']

    def test_a_prerelease_is_a_candidate(self, network):
        """The filter of the prereleases is the decision of the resolver."""
        index = network.index()
        index.add('demo', '2.0rc1')

        candidates = versions_of('demo', pages_of(network, 'demo', INDEX_URL), TARGETS)

        assert candidates[0].version == '2.0rc1'
        assert candidates[0].prerelease is True


class TestCandidateProperties:
    """The parsed version and prerelease views of a candidate."""

    def test_the_version_parse_is_cached(self):
        candidate = Candidate(version='2.0rc1', source=INDEX_URL, wheels=())

        first = candidate.key

        assert candidate.key is first
        assert str(first) == '2.0rc1'
        assert candidate.__dict__['key'] is first

    def test_the_prerelease_answer_is_cached(self):
        candidate = Candidate(version='2.0rc1', source=INDEX_URL, wheels=())
        release = Candidate(version='2.0', source=INDEX_URL, wheels=())

        assert candidate.prerelease is True
        assert 'prerelease' in candidate.__dict__
        assert release.prerelease is False

    def test_the_candidate_stays_frozen(self):
        candidate = Candidate(version='1.0', source=INDEX_URL, wheels=())

        with pytest.raises(AttributeError):
            candidate.version = '2.0'


class TestForksOfACandidate:
    """The forks a candidate is installable on."""

    ALL = (
        'windows_x64', 'windows_arm64', 'linux_x64', 'linux_arm64',
        'darwin_x64', 'darwin_arm64',
    )

    def test_a_pure_wheel_serves_every_fork(self, network):
        index = network.index()
        index.add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL), FORK_TARGETS)

        assert candidates[0].forks == self.ALL
        assert candidates[0].sdist is False

    def test_an_sdist_serves_every_fork(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0.tar.gz')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL), FORK_TARGETS)

        assert candidates[0].forks == self.ALL
        assert candidates[0].sdist is True
        assert candidates[0].wheels == ()

    @pytest.mark.parametrize('filename, forks', [
        ('demo-1.0-cp38-cp38-win_amd64.whl', ('windows_x64',)),
        ('demo-1.0-cp38-cp38-win_arm64.whl', ('windows_arm64',)),
        ('demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl', ('linux_x64',)),
        ('demo-1.0-cp38-cp38-manylinux2014_x86_64.whl', ('linux_x64',)),
        ('demo-1.0-cp38-cp38-manylinux_2_17_aarch64.whl', ('linux_arm64',)),
        ('demo-1.0-cp38-cp38-musllinux_1_2_x86_64.whl', ('linux_x64',)),
        ('demo-1.0-cp38-cp38-musllinux_1_1_aarch64.whl', ('linux_arm64',)),
        ('demo-1.0-cp38-cp38-macosx_10_9_x86_64.whl', ('darwin_x64',)),
        ('demo-1.0-cp38-cp38-macosx_14_0_x86_64.whl', ('darwin_x64',)),
        ('demo-1.0-cp38-cp38-macosx_11_0_arm64.whl', ('darwin_arm64',)),
        ('demo-1.0-cp38-cp38-macosx_15_0_arm64.whl', ('darwin_arm64',)),
        (
            'demo-1.0-cp38-cp38-macosx_11_0_universal2.whl',
            ('darwin_x64', 'darwin_arm64'),
        ),
    ])
    def test_a_platform_wheel_serves_its_forks(self, network, filename, forks):
        index = network.index()
        index.add('demo', '1.0', filename=filename)

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL), FORK_TARGETS)

        assert [candidate.version for candidate in candidates] == ['1.0']
        assert candidates[0].forks == forks

    def test_two_wheels_of_a_version_serve_the_union_of_their_forks(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL), FORK_TARGETS)

        assert candidates[0].forks == ('windows_x64', 'linux_x64')
        assert candidates[0].wheels == (
            'demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'demo-1.0-cp38-cp38-win_amd64.whl',
        )

    def test_a_sdist_covers_the_forks_without_a_wheel(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        index.add('demo', '1.0', filename='demo-1.0.tar.gz')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL), FORK_TARGETS)

        assert candidates[0].forks == self.ALL
        assert candidates[0].wheels == ('demo-1.0-cp38-cp38-win_amd64.whl',)
        assert candidates[0].sdist is True

    def test_a_wheel_of_another_python_is_no_fork(self, network):
        index = network.index()
        index.add('demo', '1.0', filename='demo-1.0-cp311-cp311-win_amd64.whl')

        assert versions_of(
            'demo', pages_of(network, 'demo', INDEX_URL), FORK_TARGETS) == []

    def test_the_index_covering_every_fork_is_preferred(self, network):
        """The first index only serves Windows: the second serves every fork."""
        network.index(MOCK_INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        network.index(INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', MOCK_INDEX_URL, INDEX_URL), FORK_TARGETS)

        assert candidates[0].source == INDEX_URL
        assert candidates[0].forks == self.ALL

    def test_the_extra_index_serves_a_version_it_covers_for_every_fork(self, network):
        network.index(MOCK_INDEX_URL).add('demo', '1.0')
        network.index(INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', MOCK_INDEX_URL, INDEX_URL), FORK_TARGETS)

        assert candidates[0].source == MOCK_INDEX_URL
        assert candidates[0].forks == self.ALL

    def test_a_source_serving_some_forks_is_not_extended_by_another(self, network):
        """Each index serves some forks: the candidate covers the chosen one only."""
        network.index(MOCK_INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        network.index(MOCK_INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl')
        network.index(INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp38-cp38-macosx_11_0_arm64.whl')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', MOCK_INDEX_URL, INDEX_URL), FORK_TARGETS)

        assert candidates[0].source == MOCK_INDEX_URL
        assert candidates[0].forks == ('windows_x64', 'linux_x64')
        assert candidates[0].wheels == (
            'demo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'demo-1.0-cp38-cp38-win_amd64.whl',
        )
        assert candidates[0].sdist is False

    def test_a_source_distribution_serves_every_fork_from_its_index(self, network):
        """The extra index only has a wheel: the primary sdist serves every fork."""
        network.index(MOCK_INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        network.index(INDEX_URL).add('demo', '1.0', filename='demo-1.0.tar.gz')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', MOCK_INDEX_URL, INDEX_URL), FORK_TARGETS)

        assert candidates[0].source == INDEX_URL
        assert candidates[0].forks == self.ALL
        assert candidates[0].wheels == ()
        assert candidates[0].sdist is True

    def test_the_sdist_index_wins_a_tie_with_a_complete_wheel_index(self, network):
        """The earlier index that covers every fork keeps its own wheels and sdist."""
        network.index(MOCK_INDEX_URL).add(
            'demo', '1.0', filename='demo-1.0-cp38-cp38-win_amd64.whl')
        network.index(MOCK_INDEX_URL).add('demo', '1.0', filename='demo-1.0.tar.gz')
        network.index(INDEX_URL).add('demo', '1.0')

        candidates = versions_of(
            'demo', pages_of(network, 'demo', MOCK_INDEX_URL, INDEX_URL), FORK_TARGETS)

        assert candidates[0].source == MOCK_INDEX_URL
        assert candidates[0].forks == self.ALL
        assert candidates[0].wheels == ('demo-1.0-cp38-cp38-win_amd64.whl',)
        assert candidates[0].sdist is True
