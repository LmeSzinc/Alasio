"""
Tests for the requirements a compile is built from
(alasio/deploy_dev/compile/requirement.py) and the forks of the compile
(alasio/deploy_dev/compile/markers.py).

The texts themselves are parsed by the parsers of the project, and their tests
are where those parsers live (tests/deploy/simple_pip/test_parse_req.py and
tests/deploy_dev/pack_server/test_parse_dep.py): this file covers what a
compile adds on top, the origin of a requirement, the PEP 503 name, and the
simplification of the markers against the six forks of the compile.
"""
import pytest

from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy_dev.compile import (
    CompileError, Forks, RequirementSpec, dependencies_of, marker_forks, requirements_of_pyproject, simplify_marker
)
from alasio.deploy_dev.compile.markers import check_client_marker, conjoin_markers, disjoin_markers
from alasio.deploy_dev.compile.requirement import PROJECT_ORIGIN
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

# The interpreter the tests compile for: a fixed python 3.8, whatever runs the
# suite (the forks are the six systems of the compile, not the running machine)
TARGET = TargetPython(py_version_info=(3, 8, 20))

ENVIRONMENTS = Forks.environments(TARGET)

ALL = {'windows_x64', 'windows_arm64', 'linux_x64', 'linux_arm64', 'darwin_x64', 'darwin_arm64'}
WINDOWS = {'windows_x64', 'windows_arm64'}
DARWIN = {'darwin_x64', 'darwin_arm64'}
LINUX = {'linux_x64', 'linux_arm64'}
POSIX = LINUX | DARWIN


class TestForkEnvironments:
    """The PEP 508 environments of the six forks of a compile."""

    def test_the_six_forks(self):
        assert [fork.name for fork in Forks.forks] == [
            'windows_x64', 'windows_arm64', 'linux_x64', 'linux_arm64',
            'darwin_x64', 'darwin_arm64',
        ]
        assert list(ENVIRONMENTS) == [fork.name for fork in Forks.forks]

    @pytest.mark.parametrize('fork, sys_platform, os_name, system, machine', [
        ('windows_x64', 'win32', 'nt', 'Windows', 'AMD64'),
        ('windows_arm64', 'win32', 'nt', 'Windows', 'ARM64'),
        ('linux_x64', 'linux', 'posix', 'Linux', 'x86_64'),
        ('linux_arm64', 'linux', 'posix', 'Linux', 'aarch64'),
        ('darwin_x64', 'darwin', 'posix', 'Darwin', 'x86_64'),
        ('darwin_arm64', 'darwin', 'posix', 'Darwin', 'arm64'),
    ])
    def test_the_system_values(self, fork, sys_platform, os_name, system, machine):
        environment = ENVIRONMENTS[fork]
        assert environment['sys_platform'] == sys_platform
        assert environment['os_name'] == os_name
        assert environment['platform_system'] == system
        assert environment['platform_machine'] == machine

    def test_the_python_version_is_the_target(self):
        for environment in ENVIRONMENTS.values():
            assert environment['python_version'] == '3.8'
            assert environment['python_full_version'] == '3.8.20'
            assert environment['implementation_version'] == '3.8.20'
            assert environment['implementation_name'] == 'cpython'
            assert environment['platform_python_implementation'] == 'CPython'

    def test_the_platform_release_and_version_are_empty(self):
        for environment in ENVIRONMENTS.values():
            assert environment['platform_release'] == ''
            assert environment['platform_version'] == ''

    def test_the_environment_does_not_depend_on_the_running_machine(self):
        """Two targets of one python version carry the same six forks."""
        other = Forks.environments(TargetPython(py_version_info=(3, 8, 20)))

        assert other == ENVIRONMENTS

    def test_the_linux_forks_carry_the_manylinux_platforms(self):
        linux = next(fork for fork in Forks.forks if fork.name == 'linux_x64')
        assert 'manylinux_2_17_x86_64' in linux.platforms
        assert 'manylinux_2_39_x86_64' in linux.platforms
        assert 'manylinux2014_x86_64' in linux.platforms
        arm = next(fork for fork in Forks.forks if fork.name == 'linux_arm64')
        assert 'manylinux_2_17_aarch64' in arm.platforms

    def test_the_linux_forks_carry_the_musllinux_platforms(self):
        linux = next(fork for fork in Forks.forks if fork.name == 'linux_x64')
        assert linux.platforms[-3:] == (
            'musllinux_1_2_x86_64', 'musllinux_1_1_x86_64', 'musllinux_1_0_x86_64')
        arm = next(fork for fork in Forks.forks if fork.name == 'linux_arm64')
        assert 'musllinux_1_2_aarch64' in arm.platforms

    def test_the_macos_forks_carry_the_version_tags(self):
        x64 = next(fork for fork in Forks.forks if fork.name == 'darwin_x64')
        arm = next(fork for fork in Forks.forks if fork.name == 'darwin_arm64')
        assert 'macosx_15_0_x86_64' in x64.platforms
        assert 'macosx_10_9_x86_64' in x64.platforms
        assert 'macosx_15_0_arm64' in arm.platforms
        assert 'macosx_11_0_arm64' in arm.platforms
        assert not any(tag.startswith('macosx_10_') for tag in arm.platforms)

    def test_the_wheel_targets_of_the_forks(self):
        targets = Forks.targets(TARGET)

        assert list(targets) == [fork.name for fork in Forks.forks]
        assert targets['windows_x64'].platforms == ['win_amd64']
        assert targets['windows_arm64'].platforms == ['win_arm64']
        assert targets['darwin_arm64'].platforms == [
            'macosx_15_0_arm64', 'macosx_14_0_arm64', 'macosx_13_0_arm64',
            'macosx_12_0_arm64', 'macosx_11_0_arm64',
        ]
        assert targets['darwin_x64'].platforms[0] == 'macosx_15_0_x86_64'
        assert targets['darwin_x64'].platforms[-1] == 'macosx_10_9_x86_64'
        assert 'musllinux_1_2_aarch64' in targets['linux_arm64'].platforms


class TestForksSingleton:
    """The forks are one singleton of the process, built lazily."""

    def test_the_forks_are_one_object(self):
        assert Forks.forks is Forks.forks
        assert Forks.names == ALL

    def test_the_forks_are_built_on_the_first_read(self):
        from alasio.ext.cache import ClassCacheOperation

        ClassCacheOperation.pop(Forks, 'forks')
        assert not ClassCacheOperation.has(Forks, 'forks')

        forks = Forks.forks

        assert ClassCacheOperation.has(Forks, 'forks')
        assert [fork.name for fork in forks] == [
            'windows_x64', 'windows_arm64', 'linux_x64', 'linux_arm64',
            'darwin_x64', 'darwin_arm64',
        ]

    def test_the_environments_are_cached_by_python_version(self):
        first = Forks.environments(TARGET)
        same = Forks.environments(TargetPython(py_version_info=(3, 8, 20)))
        other = Forks.environments(TargetPython(py_version_info=(3, 10, 0)))

        assert first is same
        assert first is ENVIRONMENTS
        assert other is not first
        assert other['linux_x64']['python_version'] == '3.10'
        assert other['linux_x64']['python_full_version'] == '3.10.0'

    def test_the_targets_are_cached_by_python_version(self):
        first = Forks.targets(TARGET)
        same = Forks.targets(TargetPython(py_version_info=(3, 8, 20)))
        other = Forks.targets(TargetPython(py_version_info=(3, 10, 0)))

        assert first is same
        assert other is not first
        assert first['linux_x64'].py_version_info == (3, 8, 20)
        assert other['linux_x64'].py_version_info == (3, 10, 0)

    def test_the_cached_targets_share_their_tag_sets(self):
        first = Forks.targets(TARGET)
        same = Forks.targets(TargetPython(py_version_info=(3, 8, 20)))

        assert first['darwin_x64'] is same['darwin_x64']
        assert (
            first['darwin_x64'].get_unsorted_tags()
            is same['darwin_x64'].get_unsorted_tags()
        )

    def test_select_a_subset_of_the_forks(self):
        selected = Forks.select(['darwin_arm64', 'windows_x64'])

        assert [fork.name for fork in selected] == ['windows_x64', 'darwin_arm64']

    @pytest.mark.parametrize('forks, message', [
        (['windows_98'], 'Unknown fork'),
        ([], 'No fork selected'),
    ])
    def test_an_invalid_selection(self, forks, message):
        with pytest.raises(CompileError, match=message):
            Forks.select(forks)

    def test_the_environments_of_a_subset(self):
        environments = Forks.environments(TARGET, ['darwin_arm64', 'windows_x64'])

        assert list(environments) == ['windows_x64', 'darwin_arm64']
        assert environments is Forks.environments(
            TargetPython(py_version_info=(3, 8, 20)), ['windows_x64', 'darwin_arm64'])
        assert environments['windows_x64'] is ENVIRONMENTS['windows_x64']

    def test_the_targets_of_a_subset(self):
        targets = Forks.targets(TARGET, ['darwin_arm64'])

        assert list(targets) == ['darwin_arm64']
        assert targets['darwin_arm64'] is Forks.targets(TARGET)['darwin_arm64']
        assert targets['darwin_arm64'].get_unsorted_tags() is (
            Forks.targets(TARGET)['darwin_arm64'].get_unsorted_tags())
        assert targets is Forks.targets(
            TargetPython(py_version_info=(3, 8, 20)), ['darwin_arm64'])


class TestSimplifyMarker:
    """The marker simplification over the forks of a compile."""

    def test_no_marker(self):
        text, forks = simplify_marker('', ENVIRONMENTS)

        assert text == ''
        assert forks == ALL

    @pytest.mark.parametrize('marker, text, forks', [
        # the four system keys keep the text of the metadata
        ("sys_platform == 'win32'", 'sys_platform == "win32"', WINDOWS),
        ('sys_platform == "win32"', 'sys_platform == "win32"', WINDOWS),
        ("sys_platform != 'win32'", 'sys_platform != "win32"', POSIX),
        ("os_name == 'nt'", 'os_name == "nt"', WINDOWS),
        ("os_name == 'posix'", 'os_name == "posix"', POSIX),
        ("platform_system == 'Darwin'", 'platform_system == "Darwin"', DARWIN),
        ("platform_system == 'Windows'", 'platform_system == "Windows"', WINDOWS),
        # platform_machine is compared literally: the three spellings of arm64
        ("platform_machine == 'arm64'", 'platform_machine == "arm64"', {'darwin_arm64'}),
        ("platform_machine == 'ARM64'", 'platform_machine == "ARM64"', {'windows_arm64'}),
        ("platform_machine == 'aarch64'", 'platform_machine == "aarch64"', {'linux_arm64'}),
        ("platform_machine == 'x86_64'", 'platform_machine == "x86_64"', {'linux_x64', 'darwin_x64'}),
        # the python version is fixed by the compile: the atom is evaluated
        ("python_version < '3.11'", '', ALL),
        ("python_version >= '3.11'", None, set()),
        ("python_full_version >= '3.8'", '', ALL),
        ("python_full_version < '3.9'", '', ALL),
        ("python_full_version == '3.10.*'", None, set()),
        # the implementation is CPython
        ("implementation_name != 'pypy'", '', ALL),
        ("implementation_name != 'PyPy'", '', ALL),
        ("implementation_name == 'pypy'", None, set()),
        ("platform_python_implementation == 'PyPy'", None, set()),
        ("platform_python_implementation == 'CPython'", '', ALL),
        # emscripten is no fork: false everywhere, and its negation is solved
        ("sys_platform == 'emscripten'", None, set()),
        ("sys_platform != 'emscripten'", '', ALL),
        # an atom fixed by the compile is dropped from the remaining condition
        ("implementation_name != 'pypy' and os_name == 'nt'", 'os_name == "nt"', WINDOWS),
        (
            "implementation_name != 'PyPy' and implementation_name != 'pypy' and os_name == 'nt'",
            'os_name == "nt"', WINDOWS),
        (
            "(implementation_name != 'pypy' and os_name == 'nt') "
            "or platform_python_implementation == 'PyPy'",
            'os_name == "nt"', WINDOWS),
        (
            "python_full_version < '3.10' and implementation_name != 'PyPy' "
            "and implementation_name != 'pypy' and os_name == 'nt'",
            'os_name == "nt"', WINDOWS),
        (
            "python_full_version >= '3.10' and implementation_name != 'PyPy' "
            "and implementation_name != 'pypy' and os_name == 'nt'",
            None, set()),
        # the system conditions keep their connectors and structure
        (
            "sys_platform == 'linux' or sys_platform == 'darwin'",
            'sys_platform == "linux" or sys_platform == "darwin"', POSIX),
        (
            "os_name == 'nt' and platform_machine == 'ARM64'",
            'os_name == "nt" and platform_machine == "ARM64"', {'windows_arm64'}),
        # a value on the left is the same condition for the client
        ("'win32' == sys_platform", '"win32" == sys_platform', WINDOWS),
        (
            "(python_full_version < '3.10' and implementation_name != 'PyPy' "
            "and implementation_name != 'pypy' and os_name == 'nt') "
            "or (python_full_version < '3.10' and implementation_name != 'PyPy' "
            "and platform_python_implementation == 'PyPy')",
            'os_name == "nt"', WINDOWS),
        # the release and version of the OS are empty strings, the limit is ignored
        ('platform_release >= "10"', None, set()),
        ('platform_version == ""', '', ALL),
    ])
    def test_simplify(self, marker, text, forks):
        actual_text, actual_forks = simplify_marker(marker, ENVIRONMENTS)

        assert actual_text == text
        assert actual_forks == forks

    def test_the_simplified_marker_has_the_forks_of_the_marker(self):
        """The text written to the lock selects the same forks as the marker."""
        for marker in (
            "sys_platform == 'win32'",
            "implementation_name != 'pypy' and os_name == 'nt'",
            "sys_platform == 'linux' or sys_platform == 'darwin'",
            "os_name == 'nt' and platform_machine == 'ARM64'",
        ):
            text, forks = simplify_marker(marker, ENVIRONMENTS)
            assert marker_forks(text, ENVIRONMENTS) == forks

    def test_marker_forks_of_an_unconditional_marker(self):
        assert marker_forks('', ENVIRONMENTS) == ALL

    def test_an_extra_marker(self):
        assert simplify_marker('extra == "http2"', ENVIRONMENTS, ['']) == (None, set())
        assert simplify_marker('extra == "http2"', ENVIRONMENTS, ['', 'http2']) == ('', ALL)

    def test_an_extra_atom_is_dropped_from_the_system_condition(self):
        text, forks = simplify_marker(
            'extra == "http2" and sys_platform == "win32"', ENVIRONMENTS, ['', 'http2'])

        assert text == 'sys_platform == "win32"'
        assert forks == WINDOWS

    def test_an_invalid_marker(self):
        with pytest.raises(CompileError, match='Invalid environment marker'):
            simplify_marker('sys_platform ==', ENVIRONMENTS)

    def test_an_undefined_comparison(self):
        with pytest.raises(CompileError, match='Invalid environment marker'):
            simplify_marker("sys_platform ~= 'win32'", ENVIRONMENTS)

    @pytest.mark.parametrize('marker', [
        "sys_platform in 'win32 darwin'",
        "sys_platform not in 'win32'",
        'sys_platform <= "win32"',
        'sys_platform >= "linux"',
    ])
    def test_a_system_marker_outside_the_client_grammar(self, marker):
        with pytest.raises(CompileError, match='Unsupported system marker'):
            simplify_marker(marker, ENVIRONMENTS)

    def test_a_marker_outside_the_client_grammar_is_resolved_away(self):
        """An atom that selects no fork never reaches the lock and is no error."""
        assert simplify_marker("sys_platform in ''", ENVIRONMENTS) == (None, set())
        assert simplify_marker("sys_platform not in ''", ENVIRONMENTS) == ('', ALL)


class TestCheckClientMarker:
    """The markers the client installer can evaluate."""

    @pytest.mark.parametrize('marker', [
        '',
        'sys_platform == "win32"',
        'os_name != "nt"',
        '"win32" == sys_platform',
        'os_name == "nt" and platform_machine == "ARM64"',
        '(sys_platform == "linux" or sys_platform == "darwin") and platform_machine != "arm64"',
    ])
    def test_a_marker_the_client_evaluates(self, marker):
        check_client_marker(marker)

    @pytest.mark.parametrize('marker', [
        'sys_platform in "win32 darwin"',
        'sys_platform not in "win32"',
        'sys_platform < "win32"',
        'sys_platform <= "win32"',
        'sys_platform >= "linux"',
        'sys_platform ~= "win32"',
        'python_full_version < "3.10"',
        'implementation_name != "pypy"',
        'platform_release >= "10"',
        'os_name == sys_platform',
    ])
    def test_a_marker_the_client_cannot_decide(self, marker):
        with pytest.raises(CompileError, match='Unsupported system marker'):
            check_client_marker(marker)


class TestMarkerCombination:
    """Combining the conditions of the requirements of one pin."""

    def test_conjoin(self):
        assert conjoin_markers('', '') == ''
        assert conjoin_markers('os_name == "nt"', '') == 'os_name == "nt"'
        assert conjoin_markers('', 'os_name == "nt"') == 'os_name == "nt"'
        assert conjoin_markers('os_name == "nt"', 'os_name == "nt"') == 'os_name == "nt"'
        assert conjoin_markers(
            'os_name == "nt"', 'sys_platform == "win32"'
        ) == '(os_name == "nt") and (sys_platform == "win32")'

    def test_disjoin(self):
        assert disjoin_markers([]) == ''
        assert disjoin_markers(['']) == ''
        assert disjoin_markers(['os_name == "nt"', '']) == ''
        assert disjoin_markers(['os_name == "nt"']) == 'os_name == "nt"'
        assert disjoin_markers(
            ['sys_platform == "darwin"', 'os_name == "nt"']
        ) == 'os_name == "nt" or sys_platform == "darwin"'
        assert disjoin_markers(
            ['sys_platform == "darwin"', 'os_name == "nt"', 'os_name == "nt"']
        ) == 'os_name == "nt" or sys_platform == "darwin"'

    def test_a_conjoined_condition_selects_the_intersection_of_forks(self):
        text = conjoin_markers('os_name == "nt"', 'platform_machine == "ARM64"')

        assert marker_forks(text, ENVIRONMENTS) == {'windows_arm64'}

    def test_a_disjoined_condition_selects_the_union_of_forks(self):
        text = disjoin_markers(['os_name == "nt"', 'sys_platform == "darwin"'])

        assert marker_forks(text, ENVIRONMENTS) == WINDOWS | DARWIN


class TestRequirementSpec:
    """The requirement model, the one value of the parser of the project."""

    def test_it_is_the_client_requirement(self):
        """The compile does not carry a shape of a requirement of its own."""
        from alasio.deploy.simple_pip.parse_req import RequirementSpec as ClientRequirement

        assert RequirementSpec is ClientRequirement

    def test_the_specifiers_are_cached_on_the_requirement(self):
        """The parse is cached on the instance, not shared between instances."""
        spec = RequirementSpec(name='demo', specifier='>=1.0,<2.0')
        first = spec.specifiers

        assert spec.specifiers is first
        assert str(first) == '<2.0,>=1.0'
        # another requirement of the same text is another constraint of another lock
        assert RequirementSpec(name='other', specifier='>=1.0,<2.0').specifiers is not first

    def test_the_specifiers_of_a_requirement_that_pins_nothing(self):
        spec = RequirementSpec(name='demo')

        assert len(spec.specifiers) == 0
        assert spec.specifiers is spec.specifiers

    def test_an_invalid_specifier_is_reported(self):
        with pytest.raises(ValueError, match='Invalid specifier'):
            _ = RequirementSpec(name='demo', specifier='>=1.0,lolwat').specifiers

    def test_an_invalid_specifier_keeps_raising(self):
        """Nothing is cached on a failure, the read is not silently empty."""
        spec = RequirementSpec(name='demo', specifier='>=1.0,lolwat')

        for _ in range(2):
            with pytest.raises(ValueError):
                _ = spec.specifiers


class TestDependenciesOf:
    """The dependencies a version declares, the Requires-Dist of a METADATA."""

    def test_the_names_and_the_ranges(self):
        deps = dependencies_of(['h11>=0.16', 'sniffio'], [''], ENVIRONMENTS, 'httpcore2')

        assert deps == [
            RequirementSpec(name='h11', specifier='>=0.16', origin='httpcore2'),
            RequirementSpec(name='sniffio', origin='httpcore2'),
        ]

    def test_the_extras_of_a_requirement_are_kept(self):
        deps = dependencies_of(['httpx[http2]>=1'], [''], ENVIRONMENTS, 'demo')

        assert deps[0].extras == ('http2',)

    def test_a_marker_of_no_fork_is_dropped(self):
        deps = dependencies_of(
            ['pywin32; sys_platform == "cygwin"'], [''], ENVIRONMENTS, 'demo')

        assert deps == []

    def test_a_marker_of_some_forks_keeps_the_system_condition(self):
        deps = dependencies_of(
            ['colorama; sys_platform == "win32"'], [''], ENVIRONMENTS, 'demo')

        assert deps == [
            RequirementSpec(
                name='colorama', marker='sys_platform == "win32"', origin='demo'),
        ]

    def test_a_marker_of_every_fork_has_no_marker(self):
        deps = dependencies_of(
            ["colorama; sys_platform != 'emscripten'"], [''], ENVIRONMENTS, 'demo')

        assert deps == [RequirementSpec(name='colorama', origin='demo')]

    def test_a_marker_of_the_fixed_python_version(self):
        assert dependencies_of(
            ["tomli; python_version < '3.11'"], [''], ENVIRONMENTS, 'demo'
        ) == [RequirementSpec(name='tomli', origin='demo')]
        assert dependencies_of(
            ["tomli; python_version >= '3.11'"], [''], ENVIRONMENTS, 'demo'
        ) == []

    def test_a_marker_of_the_cpython_implementation(self):
        deps = dependencies_of(
            ["cffi; implementation_name != 'pypy' and os_name == 'nt'"],
            [''], ENVIRONMENTS, 'demo')

        assert deps == [
            RequirementSpec(name='cffi', marker='os_name == "nt"', origin='demo'),
        ]

    def test_a_marker_of_an_extra(self):
        requires = ['h2; extra == "http2"']

        assert dependencies_of(requires, [''], ENVIRONMENTS, 'demo') == []
        assert [
            dep.name for dep in dependencies_of(requires, ['', 'http2'], ENVIRONMENTS, 'demo')
        ] == ['h2']
        assert dependencies_of(requires, ['', 'http2'], ENVIRONMENTS, 'demo')[0].marker == ''

    def test_an_invalid_requirement_is_reported(self):
        with pytest.raises(CompileError, match='Invalid requirement .* of "demo"'):
            dependencies_of(['not a requirement !'], [''], ENVIRONMENTS, 'demo')

    def test_a_dependency_that_is_not_a_version(self):
        with pytest.raises(CompileError, match='demo.* requires .*url'):
            dependencies_of(
                ['other @ https://example.com/other-1.0-py3-none-any.whl'],
                [''], ENVIRONMENTS, 'demo')

    def test_a_marker_outside_the_client_grammar_is_refused(self):
        with pytest.raises(
                CompileError,
                match='Invalid requirement .* of "trio".*Unsupported system marker'):
            dependencies_of(
                ["cffi; sys_platform in 'win32 darwin'"], [''], ENVIRONMENTS, 'trio')


class TestRequirementsOfPyproject:
    """The roots of a compile, the tables of a pyproject.toml."""

    def test_the_project_dependencies(self):
        data = {
            'project': {
                'name': 'demo',
                'dependencies': ['numpy<2', 'alasio[backend]==2.0.3'],
            },
        }

        roots = requirements_of_pyproject(data)

        assert [spec.name for spec in roots] == ['numpy', 'alasio']
        assert roots[0].specifier == '<2'
        assert roots[1].extras == ('backend',)
        assert all(spec.origin == PROJECT_ORIGIN for spec in roots)

    def test_an_optional_dependency_group(self):
        data = {
            'project': {
                'name': 'demo',
                'dependencies': ['numpy'],
                'optional-dependencies': {'dev': ['pytest>=8'], 'docs': ['sphinx']},
            },
        }

        roots = requirements_of_pyproject(data, extras=['dev'])

        assert [spec.name for spec in roots] == ['numpy', 'pytest']

    def test_every_optional_dependency_group(self):
        data = {
            'project': {
                'name': 'demo',
                'optional-dependencies': {'dev': ['pytest'], 'docs': ['sphinx']},
            },
        }

        roots = requirements_of_pyproject(data, all_extras=True)

        assert [spec.name for spec in roots] == ['pytest', 'sphinx']

    def test_an_unknown_extra(self):
        data = {'project': {'name': 'demo', 'optional-dependencies': {'dev': ['pytest']}}}

        with pytest.raises(CompileError, match='no optional dependency group "docs"'):
            requirements_of_pyproject(data, extras=['docs'])

    def test_a_dependency_group(self):
        data = {
            'project': {'name': 'demo'},
            'dependency-groups': {'lint': ['ruff>=0.16']},
        }

        roots = requirements_of_pyproject(data, groups=['lint'])

        assert [spec.name for spec in roots] == ['ruff']

    def test_an_entry_that_is_not_a_requirement(self):
        """The include-group entry of PEP 735 is not a requirement."""
        data = {
            'project': {'name': 'demo'},
            'dependency-groups': {'lint': ['ruff', {'include-group': 'test'}]},
        }

        roots = requirements_of_pyproject(data, groups=['lint'])

        assert [spec.name for spec in roots] == ['ruff']

    def test_a_poetry_project(self):
        data = {
            'tool': {
                'poetry': {
                    'name': 'demo',
                    'dependencies': {'python': '^3.8', 'numpy': '^1.24', 'httpx': '0.28.1'},
                    'group': {'dev': {'dependencies': {'pytest': '>=8'}}},
                },
            },
        }

        roots = requirements_of_pyproject(data)

        assert [(spec.name, spec.specifier) for spec in roots] == [
            ('numpy', '<2.0,>=1.24'),
            ('httpx', '==0.28.1'),
            ('pytest', '>=8'),
        ]

    def test_a_poetry_extra(self):
        data = {
            'tool': {
                'poetry': {
                    'name': 'demo',
                    'extras': {'dev': ['pytest>=8']},
                    'dependencies': {'numpy': '1.24.4'},
                },
            },
        }

        roots = requirements_of_pyproject(data, extras=['dev'])

        assert [spec.name for spec in roots] == ['numpy', 'pytest']

    def test_a_poetry_git_dependency(self):
        data = {
            'tool': {
                'poetry': {
                    'name': 'demo',
                    'dependencies': {'demo-other': {'git': 'https://example.com/x.git'}},
                },
            },
        }

        with pytest.raises(CompileError, match='names a git'):
            requirements_of_pyproject(data)

    def test_a_poetry_table_with_extras_and_markers(self):
        data = {
            'tool': {
                'poetry': {
                    'name': 'demo',
                    'dependencies': {
                        'httpx': {'version': '^2.0', 'extras': ['http2'],
                                  'markers': 'python_version < "3.9"'},
                    },
                },
            },
        }

        roots = requirements_of_pyproject(data)

        assert roots[0].extras == ('http2',)
        assert roots[0].marker == 'python_version < "3.9"'
        assert roots[0].specifier == '<3.0,>=2.0'

    def test_a_root_marker_of_another_interpreter(self):
        """A root requirement of a python the lock is not compiled for is dropped."""
        data = {
            'project': {
                'name': 'demo',
                'dependencies': ['tomli; python_version < "3.11"', 'numpy'],
            },
        }

        roots = requirements_of_pyproject(data, environments=ENVIRONMENTS)

        assert [spec.name for spec in roots] == ['tomli', 'numpy']
        assert [spec.marker for spec in roots] == ['', '']

        data['project']['dependencies'] = ['numpy', 'tomli; python_version >= "3.11"']
        roots = requirements_of_pyproject(data, environments=ENVIRONMENTS)

        assert [spec.name for spec in roots] == ['numpy']

    def test_a_root_marker_of_some_forks(self):
        data = {
            'project': {
                'name': 'demo',
                'dependencies': ['numpy', 'pywin32; sys_platform == "win32"'],
            },
        }

        roots = requirements_of_pyproject(data, environments=ENVIRONMENTS)

        assert [(spec.name, spec.marker) for spec in roots] == [
            ('numpy', ''), ('pywin32', 'sys_platform == "win32"'),
        ]

    def test_a_root_marker_outside_the_client_grammar(self):
        data = {
            'project': {
                'name': 'demo',
                'dependencies': ['cffi; sys_platform in "win32 darwin"'],
            },
        }

        with pytest.raises(CompileError, match='Unsupported system marker'):
            requirements_of_pyproject(data, environments=ENVIRONMENTS)
