"""
The versions of a distribution a compile may pick, read from its index pages.

An index page lists every file of a distribution, not its versions: the
versions are the grouping of the files by the version in their filename. A
                                                                                                                                                                                                            version is a candidate of a compile when it publishes a wheel at least one
fork of the compile can install, or a source distribution (pip builds it on
the forks a wheel does not cover), see
``alasio.deploy_dev.compile.markers.Forks``:

- a wheel of the distribution, of the version, its filename parsed by
  ``Wheel``: the enumerator never downloads a file, and the ``Requires-Python``
  and yanked attributes come from the link of the page;
- a wheel the fork can install, by tag: a version that only publishes wheels
  of other interpreters or platforms is not installable on those forks, and a
  version no fork can install is not a candidate;
- a version whose files are all yanked is not a candidate, and the yanked
  files of a version that has non yanked ones are skipped (PEP 592 lets a
  client install a yanked file only when the version is pinned exactly, a
  resolution has no reason to pick one);
- the sources are tried in the order the caller gives them, and a version is
  served by the first source that publishes an installable wheel of it on
  every fork it is installable on (a source that only covers some of the forks
  is the fallback), so a version both publish is served by the extra index in
  the ``# from`` annotation of the lock, and the primary index only supplies
  the versions the extra indexes do not carry (the versions themselves are
  compared across every index);
- two spellings of one PEP 440 version (``1.0`` and ``1.0.0``) are one
  candidate: a wheel wins over a source distribution, then the candidate
  covering more forks, then the index earlier in the pages serves it, then the
  spelling read first.

Usage:
    from alasio.deploy_dev.compile.candidates import versions_of

    candidates = versions_of('httpx2', [Index(...), Index(...)], targets)
    candidates[0].version, candidates[0].source, candidates[0].forks
"""

from typing import Tuple

from msgspec import Struct
from packaging.utils import canonicalize_name

from alasio.deploy.pip_download._specifiers import InvalidSpecifier
from alasio.deploy.pip_download._utils import check_requires_python
from alasio.deploy.pip_download._version import InvalidVersion, Version
from alasio.deploy.pip_download._wheel import InvalidWheelFilename, Wheel, is_pure_wheel
from alasio.deploy_dev.metadata.sdist import is_sdist, sdist_name_of
from alasio.ext.cache import cached_property
from alasio.logger import logger

__all__ = ['Candidate', 'Index', 'versions_of']


class Index(Struct, frozen=True):
    """
    One index a compile reads, its identity and the text a lock writes.

    Attributes:
        url (str): Base url, no trailing slash, the identity of the index
        text (str): The url as the dependency file declares it, which is the
            form the lock file writes (``--extra-index-url``, ``# from``)
        primary (bool): True for the primary index (the official one, or the
            one a project declares default), which the resolver tries after
            the extra indexes
    """
    url: str
    text: str
    primary: bool = False

    @classmethod
    def of(cls, url, primary=False):
        """
        Build an index from the url a dependency file declares.

        Args:
            url (str): Base url of the index, e.g.
                'https://py38deps.github.io/py38deps/simple/'
            primary (bool): True for the primary index. Defaults to False

        Returns:
            Index: The index, its url without the trailing slash
        """
        return cls(url=url.rstrip('/'), text=url, primary=primary)


class Candidate(Struct, frozen=True, dict=True):
    """
    One version of a distribution a compile may pick.

    Attributes:
        version (str): Version text, as the filenames spell it
        source (str): Base url of the index that serves the version
        wheels (Tuple[str, ...]): Filenames of the wheels of the chosen index,
            the preferred one first. Empty when the version only publishes a
            source distribution
        forks (Tuple[str, ...]): Names of the forks the version is installable
            on, in the order of the targets given to versions_of
        pure (bool): True when one of the wheels is a pure python wheel, which
            is what the pack channel builds a pack from
        sdist (bool): True when a fork needs the source distribution (the
            version publishes no wheel the fork can install, pip builds it)
    """
    version: str
    source: str
    wheels: Tuple[str, ...]
    forks: Tuple[str, ...] = ()
    pure: bool = False
    sdist: bool = False

    @cached_property
    def key(self):
        """
        The version, parsed on the first read and cached on the candidate.

        The sorting of a resolution and the prerelease check read the same
        candidate, so the version is parsed once per candidate.

        Returns:
            Version: The version, for the ordering of a resolution
        """
        return Version(self.version)

    @cached_property
    def prerelease(self):
        """
        Whether the version is one a resolution only picks when it is asked for.

        A prerelease (``1.0rc1``) and a development release (``1.0.dev1``) are
        both excluded from a resolution that does not name one, which is the
        rule of PEP 440 and of pip. Cached on the candidate, the answer is
        asked once per candidate by the resolver.

        Returns:
            bool: True when the version is a prerelease or a development release
        """
        return self.key.is_prerelease


def _requires_python_ok(link, target):
    """
    Whether the target interpreter satisfies the Requires-Python of a link.

    A link without the attribute is fine, and a value that does not parse is
    taken as fine too: a broken specifier of an index must not hide a file from
    every client, the answer pip gives (see pack_deps.resolve).

    Args:
        link (Link): Link of the index page
        target (TargetPython): The interpreter the lock is compiled for

    Returns:
        bool: True when the file allows the interpreter
    """
    if not link.requires_python:
        return True
    try:
        return check_requires_python(link.requires_python, target.py_version_info)
    except InvalidSpecifier as e:
        logger.debug(
            f'Ignoring invalid Requires-Python of "{link.show_url}": '
            f'{link.requires_python!r}, {e}')
        return True


def _best_source(coverage, forks, rank):
    """
    The index that serves a version, the one covering its forks best.

    The first index (in the page order) that serves the version on every fork
    it is installable on wins; when no index covers every fork, the index
    covering the most forks, the earlier one on a tie.

    Args:
        coverage (dict[str, frozenset[str]]): Source url -> the forks the
            index can serve the version on
        forks (frozenset[str]): The forks the version is installable on
        rank (dict[str, int]): Index url -> position in the page order

    Returns:
        str: The base url of the index
    """
    complete = [
        source for source, covered in coverage.items() if forks <= covered]
    if complete:
        return min(complete, key=lambda source: rank[source])
    return min(
        coverage, key=lambda source: (-len(coverage[source]), rank[source]))


def versions_of(name, pages, targets):
    """
    The versions of a distribution a compile may pick, highest first.

    A version is a candidate when at least one fork can install it: through a
    wheel the fork supports, or through the source distribution (pip builds
    it). The forks it is installable on are the ``forks`` of the candidate.

    Args:
        name (str): Distribution name, any case and separator style
        pages (Iterable[Tuple[Index, PackageIndex]]): The pages of the
            indexes, in the order they are preferred
        targets (dict[str, TargetPython]): Fork name -> the interpreter the
            fork installs for, in the order of the forks

    Returns:
        list[Candidate]: The candidates, highest version first. A version is
            in the list once, served by the index that covers its forks best
    """
    dist = canonicalize_name(name)
    fork_names = tuple(targets)
    tags = {fork: target.get_unsorted_tags() for fork, target in targets.items()}
    # the Requires-Python is the same python version for every fork
    any_target = next(iter(targets.values()))
    # {(version, source): {fork: [(wheel, yanked)]}}, the wheels each fork
    # supports
    files = {}
    # {(version, source): filename} of the source distributions
    sdists = {}
    # the version texts in the order the pages spell them, the first spelling
    # read of an equivalent version is the one the candidate keeps
    order = []
    seen = set()
    # the Requires-Python of a page is one value repeated by every file of it:
    # the check is parsed once per value, not once per file
    compatible = {}

    def allows(link):
        value = link.requires_python
        if not value:
            return True
        known = compatible.get(value)
        if known is None:
            known = compatible[value] = _requires_python_ok(link, any_target)
        return known

    for index, page in pages:
        for link in page.links:
            # the filename is a property of the url, parsed once per link here
            # while the loop reads it three times
            filename = link.filename
            if is_sdist(filename):
                parsed = sdist_name_of(filename)
                if not parsed or canonicalize_name(parsed[0]) != dist:
                    continue
                # an sdist installs on the interpreters its Requires-Python
                # allows, exactly like a wheel: pip builds it only there
                if not allows(link):
                    continue
                # a yanked sdist is skipped like a yanked wheel, the version
                # takes part through its non yanked files only
                if link.is_yanked:
                    continue
                if parsed[1] not in seen:
                    seen.add(parsed[1])
                    order.append(parsed[1])
                sdists[(parsed[1], index.url)] = filename
                continue
            if not link.is_wheel:
                continue
            try:
                wheel = Wheel(filename)
            except InvalidWheelFilename:
                continue
            if wheel.name != dist:
                continue
            if not allows(link):
                continue
            supported = [fork for fork in fork_names if wheel.supported(tags[fork])]
            if not supported:
                continue
            for fork in supported:
                files.setdefault((wheel.version, index.url), {}).setdefault(
                    fork, []).append((wheel, bool(link.is_yanked)))
            if wheel.version not in seen:
                seen.add(wheel.version)
                order.append(wheel.version)

    # the non yanked wheels of a version each source serves for each fork
    # {version: {source: {fork: [wheel]}}}
    version_sources = {}
    for (version, source), by_fork in files.items():
        wheels = {}
        for fork, entries in by_fork.items():
            # the yanked files of a version are never picked, a source that
            # only publishes yanked wheels of the version does not serve it
            kept = [wheel for wheel, is_yanked in entries if not is_yanked]
            if kept:
                kept.sort(
                    key=lambda wheel: (not is_pure_wheel(wheel.file_tags), wheel.filename))
                wheels[fork] = kept
        if wheels:
            version_sources.setdefault(version, {})[source] = wheels

    # the sources that publish a source distribution of a version
    # {version: [source]}
    sdist_sources = {}
    for version, source in sdists:
        sdist_sources.setdefault(version, []).append(source)

    # a version is served by one index, the one covering its forks best: the
    # preference is the order of the pages
    rank = {index.url: position for position, (index, _) in enumerate(pages)}
    all_forks = frozenset(fork_names)
    out = {}
    for version in order:
        source_wheels = version_sources.get(version, {})
        sources_sdist = set(sdist_sources.get(version, ()))
        if not source_wheels and not sources_sdist:
            continue
        # the forks each index can serve the version on: the forks its wheels
        # cover, or every fork when it publishes a source distribution (pip
        # builds the source distribution on every fork)
        coverage = {
            source: frozenset(wheels) for source, wheels in source_wheels.items()
        }
        for source in sources_sdist:
            coverage[source] = all_forks
        forks = frozenset().union(*coverage.values())
        if not forks:
            continue
        source = _best_source(coverage, forks, rank)
        # the pin names one index: the candidate covers the forks that index
        # serves, a fork only another index serves is not a fork of the pin
        forks = coverage[source]
        wheels = []
        seen = set()
        for fork in fork_names:
            for wheel in source_wheels.get(source, {}).get(fork, ()):
                if wheel.filename in seen:
                    continue
                seen.add(wheel.filename)
                wheels.append(wheel)
        wheels.sort(
            key=lambda wheel: (not is_pure_wheel(wheel.file_tags), wheel.filename))
        try:
            key = Version(version)
        except InvalidVersion:
            logger.debug(f'Ignoring an invalid version of "{name}": {version!r}')
            continue
        entry = (
            source,
            wheels,
            forks,
            source in sources_sdist and not forks.issubset(
                frozenset(source_wheels.get(source, {}))),
            version,
        )
        current = out.get(key)
        # two spellings of one PEP 440 version (e.g. 1.0 and 1.0.0) are one
        # version of the distribution: a wheel is preferred over a source
        # distribution, then the candidate covering more forks, then the index
        # earlier in the pages, then the first spelling read
        if current is not None:
            current_source, current_wheels, current_forks, _current_sdist, _ = current
            if (
                (not current_wheels, -len(current_forks), rank[current_source])
                <= (not wheels, -len(forks), rank[source])
            ):
                continue
        out[key] = entry
    candidates = [
        Candidate(
            version=version,
            source=source,
            wheels=tuple(wheel.filename for wheel in wheels),
            forks=tuple(fork for fork in fork_names if fork in forks),
            pure=any(is_pure_wheel(wheel.file_tags) for wheel in wheels),
            sdist=sdist,
        )
        for source, wheels, forks, sdist, version in out.values()
    ]
    candidates.sort(key=lambda candidate: candidate.key, reverse=True)
    return candidates


def sdist_versions_of(name, pages):
    """
    The versions a distribution publishes as a source distribution only.

    A version of this set is a candidate, its dependencies are read from the
    archive (see metadata.sdist), and the pack channel never serves it. The
    set is reported when such a version cannot be read at all.

    Args:
        name (str): Distribution name
        pages (Iterable[Tuple[Index, PackageIndex]]): The pages of the compile

    Returns:
        set[str]: The version texts that only have an sdist
    """
    dist = canonicalize_name(name)
    sdist = set()
    wheel = set()
    for _, page in pages:
        for link in page.links:
            filename = link.filename
            if link.is_wheel:
                try:
                    parsed = Wheel(filename)
                except InvalidWheelFilename:
                    continue
                if parsed.name == dist:
                    wheel.add(parsed.version)
                continue
            parsed = sdist_name_of(filename)
            if parsed is None:
                continue
            if canonicalize_name(parsed[0]) != dist:
                continue
            sdist.add(parsed[1])
    return sdist - wheel
