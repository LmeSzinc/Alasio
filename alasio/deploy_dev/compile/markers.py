"""
The system forks a compile resolves for, and the PEP 508 markers of the pins.

A compile resolves one Python version (the one of the ``TargetPython`` it is
given) for CPython on three operating systems and two architectures: the six
forks of ``Forks.forks``. The forks are a process-wide singleton built on the
first read: importing this module builds no platform tag list. A dependency is
pinned once for every fork, and the lock writes the marker that selects the
forks the dependency is needed on:

- the Python version and the interpreter implementation are fixed by the
  compile (the target version, CPython, no PyPy and no emscripten): the marker
  atoms on them are evaluated here and never reach the lock;
- a marker atom on a system key (``sys_platform``, ``os_name``,
  ``platform_system``, ``platform_machine``) is kept with the text the
  metadata of the distribution declares (``os_name == 'nt'`` stays an
  ``os_name`` condition, it is not translated to ``sys_platform == 'win32'``);
  a condition that holds on every fork is dropped, a condition that holds on
  no fork drops the requirement, and the rest is written into the lock as it
  was declared;
- the pins of one resolution are a single version per name: a marker only
  says on which forks the dependency is needed, never that two forks take two
  versions of the same name (see ``conjoin_markers`` / ``disjoin_markers`` of
  the conditions collected for a pin).

The wheel tags of a fork are the platforms of the three systems: the Windows
and macOS tags of the architecture (macOS 15 down to the first release of the
architecture), the PEP 600 manylinux names from glibc 2.39 down to 2.17 and
the PEP 656 musllinux names for Linux.

Usage:
    from alasio.deploy_dev.compile.markers import Forks, simplify_marker

    environments = Forks.environments(target)
    text, forks = simplify_marker("os_name == 'nt'", environments)
"""

from typing import Tuple

from msgspec import Struct
from packaging._parser import Op, Value, Variable
from packaging.markers import InvalidMarker, Marker, UndefinedComparison

from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy.simple_pip.parse_req import SYSTEM_ENVIRONMENT_KEYS
from alasio.deploy_dev.compile.errors import CompileError
from alasio.deploy_dev.metadata.requirements import PLATFORMS, marker_environments
from alasio.ext.cache import cached_class_property_threadsafe

__all__ = [
    'Forks',
    'Fork',
    'check_client_marker',
    'conjoin_markers',
    'disjoin_markers',
    'marker_forks',
    'simplify_marker',
]


class Fork(Struct, frozen=True):
    """
    One system and architecture a compile resolves for.

    Attributes:
        name (str): Name of the fork, e.g. 'windows_x64'
        sys_platform (str): Value of ``sys_platform`` of the fork
        os_name (str): Value of ``os_name`` of the fork
        platform_system (str): Value of ``platform_system`` of the fork
        platform_machine (str): Value of ``platform_machine`` of the fork
        platforms (Tuple[str, ...]): Platform tags the wheels of the fork
            carry, most preferred first (see ``TargetPython.platforms``)
    """
    name: str
    sys_platform: str
    os_name: str
    platform_system: str
    platform_machine: str
    platforms: Tuple[str, ...]


def _manylinux_platforms(arch):
    """
    The Linux platform tags of one architecture.

    The PEP 600 names from glibc 2.39 down to 2.17, then the legacy alias
    ``manylinux2014`` (the tag module expands it to ``manylinux2010`` and
    ``manylinux1``).

    Args:
        arch (str): Architecture, e.g. 'x86_64' or 'aarch64'

    Returns:
        Tuple[str, ...]: The platform tags, most preferred first
    """
    return tuple(
        [f'manylinux_2_{minor}_{arch}' for minor in range(39, 16, -1)]
        + [f'manylinux2014_{arch}']
    )


def _musllinux_platforms(arch):
    """
    The musllinux platform tags of one architecture.

    PEP 656: the minor releases of musl 1.x, from 1.2 down to 1.0, the tags
    the compatibility tags module generates for a musl 1.2 system.

    Args:
        arch (str): Architecture, e.g. 'x86_64' or 'aarch64'

    Returns:
        Tuple[str, ...]: The platform tags, most preferred first
    """
    return tuple(f'musllinux_1_{minor}_{arch}' for minor in range(2, -1, -1))


def _linux_platforms(arch):
    """
    The Linux platform tags of one architecture: manylinux and musllinux.

    Args:
        arch (str): Architecture, e.g. 'x86_64' or 'aarch64'

    Returns:
        Tuple[str, ...]: The platform tags, most preferred first
    """
    return _manylinux_platforms(arch) + _musllinux_platforms(arch)


class Forks:
    """
    The forks of a compile: the one global set of the process.

    The six forks and their wheel platform tags do not depend on the lock:
    they are built on the first read and kept on the class (cached class
    properties), so importing this module builds no platform tag list and
    every compile of the process shares the same fork objects. The PEP 508
    environments and the wheel tag targets depend only on the Python version
    of the compile: they are built once per version and kept in the class
    caches, so a process that compiles several locks of one Python version (a
    test session, a repeated run of the pack server) builds the compatibility
    tags once.

    The environments and targets returned by the class belong to the class:
    a caller must not mutate them.

    Usage:
        forks = Forks.forks                  # tuple[Fork, ...]
        names = Forks.names                  # frozenset[str]
        environments = Forks.environments(target)
        targets = Forks.targets(target)
    """

    # The environments and targets of the Python versions the process read,
    # see environments() and targets()
    _environments = {}
    _targets = {}

    @cached_class_property_threadsafe
    def forks(cls):
        """
        The six forks of the compile, in the order of PLATFORMS.

        Built on the first read and kept on the class: the platform tags of
        Linux and macOS are long lists and the import of the module does not
        build them.

        Returns:
            Tuple[Fork, ...]: The forks
        """
        # The names of the six forks and the macOS release lists are built
        # here, with the forks themselves: the module import keeps no table
        # of its own, see the class docstring.
        #
        # The platform_machine values are the ones platform.machine() gives
        # on each system: the spelling differs between the three (AMD64 /
        # x86_64, ARM64 / aarch64 / arm64), and the rows come from PLATFORMS,
        # the forks the pack closure takes the union over.
        #
        # The macOS versions of the two forks, newest first. macOS 15 is the
        # newest release the project targets (the macos-15 runners); the
        # deployment targets of the wheels go back to 10.9 on x86_64 (the
        # oldest target of the python 3.8 wheels) and to 11.0 on arm64 (the
        # first arm64 release). 10.16 is the version a python built against
        # an older SDK reports on macOS 11, the compatibility tags of the
        # system carry it too.
        fork_names = {
            ('win32', 'AMD64'): 'windows_x64',
            ('win32', 'ARM64'): 'windows_arm64',
            ('linux', 'x86_64'): 'linux_x64',
            ('linux', 'aarch64'): 'linux_arm64',
            ('darwin', 'x86_64'): 'darwin_x64',
            ('darwin', 'arm64'): 'darwin_arm64',
        }
        macos_versions = {
            'x86_64': tuple(
                [(major, 0) for major in range(15, 10, -1)]
                + [(10, minor) for minor in range(16, 8, -1)]),
            'arm64': tuple((major, 0) for major in range(15, 10, -1)),
        }

        def platforms_of(sys_platform, machine):
            """
            The wheel platform tags of one fork, most preferred first.

            Args:
                sys_platform (str): Value of ``sys_platform`` of the fork
                machine (str): Value of ``platform_machine`` of the fork

            Returns:
                Tuple[str, ...]: The platform tags
            """
            if sys_platform == 'win32':
                arch = 'amd64' if machine == 'AMD64' else 'arm64'
                return (f'win_{arch}',)
            if sys_platform == 'linux':
                return _linux_platforms(machine)
            return tuple(
                f'macosx_{major}_{minor}_{machine}'
                for major, minor in macos_versions[machine])

        return tuple(
            Fork(
                name=fork_names[(sys_platform, machine)],
                sys_platform=sys_platform,
                os_name='nt' if sys_platform == 'win32' else 'posix',
                platform_system=system,
                platform_machine=machine,
                platforms=platforms_of(sys_platform, machine),
            )
            for sys_platform, system, machine in PLATFORMS
        )

    @cached_class_property_threadsafe
    def names(cls):
        """
        The names of the forks of the compile, the set a marker is checked
        against.

        Returns:
            frozenset[str]: The fork names, see forks
        """
        return frozenset(fork.name for fork in cls.forks)

    @classmethod
    def select(cls, forks=None):
        """
        The forks of a compile, a subset of the six by name.

        The subset keeps the order of Forks.forks whatever order the names are
        given in, so a lock compiled for a subset is reproducible. The empty
        subset is refused: a compile resolves at least one system.

        Args:
            forks (Iterable[str] | None): Names of the forks, e.g. the six names
                of Forks.forks. Defaults to None, every fork

        Returns:
            Tuple[Fork, ...]: The forks, in the order of Forks.forks

        Raises:
            CompileError: If a name is not one of the forks, or no fork is given
        """
        if forks is None:
            return cls.forks
        names = set(forks)
        unknown = sorted(name for name in names if name not in cls.names)
        if unknown:
            raise CompileError(
                f'Unknown fork {", ".join(repr(name) for name in unknown)}: '
                f'the forks are {", ".join(fork.name for fork in cls.forks)}')
        if not names:
            raise CompileError(
                f'No fork selected: a compile resolves at least one of '
                f'{", ".join(fork.name for fork in cls.forks)}')
        return tuple(fork for fork in cls.forks if fork.name in names)

    @classmethod
    def environments(cls, target, forks=None):
        """
        The PEP 508 environments of the forks of a compile.

        The Python version and the interpreter implementation are those of
        the compile (the target version, CPython); the system keys are those
        of the forks, see
        alasio.deploy_dev.metadata.requirements.marker_environments. Built
        once per Python version and fork subset and kept on the class: the
        environments depend on the version of the target and the forks only.

        Args:
            target (TargetPython): The interpreter the lock is compiled for
            forks (Iterable[str] | None): Names of the forks, None for every
                fork, see select

        Returns:
            dict[str, dict[str, str]]: Fork name -> environment, in the order
                of the selected forks. The mapping belongs to the class

        Raises:
            CompileError: If a name is not one of the forks, or no fork is given
        """
        selected = cls.select(forks)
        names = tuple(fork.name for fork in selected)
        key = (target.py_version_info, names)
        environments = cls._environments.get(key)
        if environments is None:
            all_names = tuple(fork.name for fork in cls.forks)
            full = cls._environments.get((target.py_version_info, all_names))
            if full is None:
                full = dict(zip(
                    (fork.name for fork in cls.forks), marker_environments(target)))
                cls._environments[(target.py_version_info, all_names)] = full
            if names == all_names:
                environments = full
            else:
                environments = {name: full[name] for name in names}
            cls._environments[key] = environments
        return environments

    @classmethod
    def targets(cls, target, forks=None):
        """
        The wheel tags targets of the forks of a compile.

        Built once per Python version and fork subset and kept on the class:
        the targets depend on the version of the target and the forks only, and
        the compatibility tags of a target are read on their first use, so a
        process that compiles the same version reuses the same target objects
        and tag sets.

        Args:
            target (TargetPython): The interpreter the lock is compiled for
            forks (Iterable[str] | None): Names of the forks, None for every
                fork, see select

        Returns:
            dict[str, TargetPython]: Fork name -> target, in the order of the
                selected forks. The mapping belongs to the class

        Raises:
            CompileError: If a name is not one of the forks, or no fork is given
        """
        selected = cls.select(forks)
        names = tuple(fork.name for fork in selected)
        key = (target.py_version_info, names)
        targets = cls._targets.get(key)
        if targets is None:
            all_names = tuple(fork.name for fork in cls.forks)
            full = cls._targets.get((target.py_version_info, all_names))
            if full is None:
                full = {
                    fork.name: TargetPython(
                        platforms=list(fork.platforms),
                        py_version_info=target.py_version_info,
                        implementation='cp',
                    )
                    for fork in cls.forks
                }
                cls._targets[(target.py_version_info, all_names)] = full
            if names == all_names:
                targets = full
            else:
                targets = {name: full[name] for name in names}
            cls._targets[key] = targets
        return targets


def marker_forks(marker, environments):
    """
    The forks a simplified system marker applies to.

    Args:
        marker (str): Marker text, '' for every fork
        environments (dict[str, dict[str, str]]): Fork name -> PEP 508
            environment, see Forks.environments

    Returns:
        frozenset[str]: The names of the forks the marker applies to

    Raises:
        CompileError: If the marker does not parse
    """
    text = (marker or '').strip()
    if not text:
        return frozenset(environments)
    try:
        parsed = Marker(text)
    except InvalidMarker as e:
        raise CompileError(f'Invalid environment marker "{marker}": {e}') from None
    return frozenset(
        name
        for name, environment in environments.items()
        if parsed.evaluate({**environment, 'extra': ''})
    )


def _format_atom(atom):
    """
    The PEP 508 text of one marker comparison.

    Args:
        atom (tuple): (Variable | Value, Op, Variable | Value) of the marker

    Returns:
        str: The comparison, e.g. 'os_name == "nt"'
    """
    return ' '.join(node.serialize() for node in atom)


def _atom_value(atom, environments, fork_names, all_forks, cache):
    """
    Simplify one marker comparison over the forks.

    The atom is evaluated on every fork: the text is dropped when it holds on
    every fork (''), the atom is false (None) when it holds on none, and the
    original text is kept when it selects some forks.

    Args:
        atom (tuple): The comparison of the marker AST
        environments (dict[str, dict[str, str]]): Fork name -> environment
            (the expanded extra included)
        fork_names (Tuple[str, ...]): The fork names, in the order of the
            environments
        all_forks (frozenset[str]): Every fork
        cache (dict): {atom text: (text, forks)}, the atoms already evaluated

    Returns:
        tuple[str | None, frozenset[str]]: The simplified text and the forks
            the atom holds on
    """
    text = _format_atom(atom)
    known = cache.get(text)
    if known is not None:
        return known
    probe = Marker(text)
    forks = frozenset(name for name in fork_names if probe.evaluate(environments[name]))
    if not forks:
        value = (None, forks)
    elif forks == all_forks:
        value = ('', forks)
    else:
        value = (text, forks)
    cache[text] = value
    return value


def _combine_markers(values, connector, all_forks):
    """
    Combine simplified values with 'and' or 'or'.

    Args:
        values (list[tuple[str | None, frozenset[str]]]): The values
        connector (str): 'and' or 'or'
        all_forks (frozenset[str]): Every fork

    Returns:
        tuple[str | None, frozenset[str]]: The combined text and forks
    """
    if connector == 'and':
        forks = all_forks
        for _text, value_forks in values:
            forks = forks & value_forks
    else:
        forks = frozenset()
        for _text, value_forks in values:
            forks = forks | value_forks

    if not forks:
        return None, forks
    if forks == all_forks:
        return '', forks
    texts = list(dict.fromkeys(text for text, _value_forks in values if text))
    if len(texts) == 1:
        return texts[0], forks
    return (
        f' {connector} '.join(
            f'({text})' if ' and ' in text or ' or ' in text else text
            for text in texts
        ),
        forks,
    )


def _simplify_items(items, environments, fork_names, all_forks, cache):
    """
    Simplify a list of the marker AST (one 'and' / 'or' level).

    The list is the form of ``packaging.markers.Marker._markers``: items
    joined by 'and' or 'or' strings, a parenthesized group is a nested list.

    Args:
        items (list): The items of the level
        environments (dict[str, dict[str, str]]): Fork name -> environment
        fork_names (Tuple[str, ...]): The fork names, in the order of the
            environments
        all_forks (frozenset[str]): Every fork
        cache (dict): {atom text: (text, forks)}, the atoms already evaluated

    Returns:
        tuple[str | None, frozenset[str]]: The simplified text and forks
    """
    groups = [[]]
    for item in items:
        if item == 'or':
            groups.append([])
        elif item != 'and':
            groups[-1].append(item)

    terms = []
    for group in groups:
        values = []
        for item in group:
            if isinstance(item, list):
                values.append(
                    _simplify_items(item, environments, fork_names, all_forks, cache))
            else:
                values.append(
                    _atom_value(item, environments, fork_names, all_forks, cache))
        terms.append(_combine_markers(values, 'and', all_forks))
    return _combine_markers(terms, 'or', all_forks)


def check_client_marker(marker):
    """
    Check that a marker written to a lock is one the client can decide.

    The installer evaluates only the system conditions it knows: a comparison
    of one of the four system keys with a string value using '==' or '!='
    (see alasio.deploy.simple_pip.parse_req). A marker outside that grammar is
    unknown to the installer and its pin would be installed on every machine,
    so a compile refuses to write it.

    Args:
        marker (str): Marker text written to the lock, '' for none

    Raises:
        CompileError: If the marker does not parse, or an atom of it is
            outside the restricted grammar of the client
    """
    text = (marker or '').strip()
    if not text:
        return
    try:
        parsed = Marker(text)
    except InvalidMarker as e:
        raise CompileError(f'Invalid environment marker "{marker}": {e}') from None
    pending = [parsed._markers]
    while pending:
        for item in pending.pop():
            if isinstance(item, list):
                pending.append(item)
                continue
            if not isinstance(item, tuple):
                continue
            left, op, right = item
            if isinstance(left, Variable):
                key_node, value_node = left, right
            elif isinstance(right, Variable):
                key_node, value_node = right, left
            else:
                raise CompileError(_unsupported_marker(text, item))
            if (
                not isinstance(value_node, Value)
                or not isinstance(op, Op)
                or op.value not in ('==', '!=')
                or key_node.value not in SYSTEM_ENVIRONMENT_KEYS
            ):
                raise CompileError(_unsupported_marker(text, item))


def _unsupported_marker(text, atom):
    """
    The message of a marker the client cannot evaluate.

    Args:
        text (str): Marker text of the pin
        atom (tuple): The offending comparison of the marker AST

    Returns:
        str: The message
    """
    return (
        f'Unsupported system marker "{_format_atom(atom)}" in "{text}": '
        f'the client evaluates only {", ".join(SYSTEM_ENVIRONMENT_KEYS)} '
        f'with "==" or "!=" against a string value')


def simplify_marker(marker, environments, extras=('',)):
    """
    Simplify a marker to the system condition that stays in the lock.

    The marker is evaluated on every fork with the fixed Python version and
    interpreter implementation of the compile and with each expanded extra of
    ``extras``: the atoms on those fixed keys (and the atoms on emscripten,
    which holds on no fork) are resolved here, the remaining system conditions
    keep the text the metadata declares.

    Args:
        marker (str): PEP 508 marker text, '' for none
        environments (dict[str, dict[str, str]]): Fork name -> PEP 508
            environment, see Forks.environments
        extras (Iterable[str]): The extras being expanded, the base
            dependencies are the empty extra. Defaults to ('',)

    Returns:
        tuple[str | None, frozenset[str]]: The system marker text ('' when the
            requirement applies on every fork, None when it applies on none)
            and the forks it applies to

    Raises:
        CompileError: If the marker does not parse, cannot be evaluated, or
            an atom that stays in the lock is outside the restricted system
            grammar of the client
    """
    text = (marker or '').strip()
    all_forks = frozenset(environments)
    if not text:
        return '', all_forks
    try:
        parsed = Marker(text)
    except InvalidMarker as e:
        raise CompileError(f'Invalid environment marker "{marker}": {e}') from None

    fork_names = tuple(environments)
    extras = list(dict.fromkeys(extras)) or ['']
    results = []
    for extra in extras:
        extra_environments = {
            name: {**environment, 'extra': extra}
            for name, environment in environments.items()
        }
        try:
            results.append(
                _simplify_items(
                    parsed._markers, extra_environments, fork_names, all_forks, {}))
        except UndefinedComparison as e:
            raise CompileError(f'Invalid environment marker "{marker}": {e}') from None

    forks = frozenset()
    for _value_text, value_forks in results:
        forks = forks | value_forks
    if not forks:
        return None, forks
    if forks == all_forks:
        return '', forks
    texts = list(dict.fromkeys(value_text for value_text, _value_forks in results if value_text))
    if len(texts) == 1:
        simplified = texts[0]
    else:
        simplified = ' or '.join(
            f'({value_text})'
            if ' and ' in value_text or ' or ' in value_text
            else value_text
            for value_text in texts
        )
    # a marker the client cannot decide would be installed on every system:
    # the lock refuses it here rather than mean something else on the client
    check_client_marker(simplified)
    return simplified, forks


def conjoin_markers(left, right):
    """
    The condition that holds when both conditions hold.

    The texts are kept as declared (only joined with 'and'), so the lock
    keeps the wording of the metadata of the distributions.

    Args:
        left (str): Marker text of the parent requirement, '' for none
        right (str): Marker text of the child requirement, '' for none

    Returns:
        str: The joined marker text, '' when one of them is unconditional
    """
    if not left:
        return right
    if not right:
        return left
    if left == right:
        return left
    return f'({left}) and ({right})'


def disjoin_markers(markers):
    """
    The condition that holds when any of the conditions holds.

    Args:
        markers (Iterable[str]): Marker texts of the requirements of one pin,
            '' for an unconditional requirement

    Returns:
        str: '' when one of them is unconditional or none is given, the one
            text when only one distinct condition is given, the distinct
            conditions joined with 'or' otherwise
    """
    texts = set()
    for marker in markers:
        if not marker:
            return ''
        texts.add(marker)
    if not texts:
        return ''
    if len(texts) == 1:
        return texts.pop()
    return ' or '.join(
        f'({text})' if ' and ' in text or ' or ' in text else text
        for text in sorted(texts)
    )
