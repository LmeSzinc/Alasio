"""
Download the wheels of a distribution version from a PyPI simple index.

The fetcher is the client side counterpart of
`alasio/deploy_dev/pack_server/fetch_wheel.py`: it takes `(name, version)` and
downloads the wheels that match `mode` into the folder the caller gave, with
the index parsed by the ported pip helpers (`_link`, `_wheel`, `_utils`):

- `DOWNLOAD_MODE_CURRENT` (`current`): the wheel the target interpreter
  installs, the most preferred of the wheels compatible with it (the running
  one by default) by the tag preference of PEP 425. One interpreter installs
  one wheel of a version, so the other compatible wheels of the version are
  not transferred;
- `DOWNLOAD_MODE_PY3_ANY` (`py3-any`): every pure python wheel of python 3
  (`none-any` ABI and platform), the semantics of the release side wheel fetch;
- `DOWNLOAD_MODE_ALL` (`all`): every wheel of the version, whatever its tags.

The index page is probe-driven, like the pack server: `get_package_index()`
and `download()` serve the page path through `AsyncProbe.fetch()` and pass the
work of the path as a function of their own, so the mirror is resolved by the
record of the machine or by a probe of the page; a failure the domain declares
(`WheelNotFoundError`) or an HTTP error leaves that mirror out of the path and
falls back to the other candidates, one chain per group (see
AsyncProbe.fallback):

- `get_package_index(name)` requests `{mirror}/{dist-key}/` and returns the
  page: the links parsed from it, the body as the mirror served it and the url
  it was served at. A fetcher built with `html=True` requests
  `{mirror}/{dist-key}/index.html` instead, the page of the pack server on a
  static host that does not redirect a folder to its index page. The probe of
  the path is the default HEAD of the probe layer: the page of a big
  distribution is large (the page of numpy is a few MB), a probe must not
  transfer it. The page is fetched once by the work of the flow, on the
  selected mirror. The body answers the caller that keeps a snapshot of the
  page instead of only its links (the pack server caches the page of a version,
  see fetch_wheel); the optional `select` step answers the flow that asks a
  question about the page, and it runs inside the probe, so a page without the
  answer is a failure of the mirror like a page that does not parse (see
  download());
- `get_wheel(url)` downloads one wheel of a page by the absolute url of its
  link, and returns the wheel with the digests of its bytes. A page may point
  at a files host of its own (files.pythonhosted.org), so the url is used as it
  is and the transfer goes through the http client alone: the file is not
  served by the mirror, and there is no path of the mirror to probe. The mirror
  is the one `get_package_index()` selected.

`download(name, version, mode)` is the two steps: the page of the distribution
is fetched and filtered by `select_wheels()`, then the selected wheels are
downloaded by `get_wheel()`. `current` answers the one wheel its interpreter
installs and transfers only that file; `py3-any` and `all` transfer every
selected wheel. The selection runs inside the work of the page, so a page that
has no wheel of the version, or a wheel download rejected with an HTTP status
error (the mirror links files it does not serve), counts as a failure of that
mirror: the probe layer leaves the mirror out of the path and falls back to
the other candidates; the mirror that serves the path is committed as the
selection, and the failure that triggered the fallback is raised when no
candidate serves the path. Two chains of the fallback may download the same
wheel into the same file: the lock of the destination file makes the second
one wait and find the file by its hash. A candidate whose file is already in
the folder and matches the hash of its link is skipped, a downloaded file is
checked against the hash of its link before it is put at the final path (a
mismatch raises WheelHashError and no file is written).

`get_metadata(url)` fetches the PEP 658 metadata file of one wheel, the
`METADATA` the index serves next to it: a caller that only needs the headers of
a distribution, e.g. its `Requires-Dist` lines, reads a few KB instead of the
whole wheel.

The files of a distribution are never extracted or installed here: the caller
decides what happens to them (install, keep, delete), the fetcher only writes
them and returns their paths.

Usage:
    from alasio.deploy.pip_download.pypi_file import DOWNLOAD_MODE_CURRENT, PypiFile

    pypi = PypiFile(mirrors, dest)
    files = await pypi.download('numpy', '2.1.0', DOWNLOAD_MODE_CURRENT)
    await pypi.aclose()
"""

import hashlib
from typing import Dict, List, Literal

import msgspec
import trio

from alasio.deploy.httpclient.probe_async import AsyncHttpProbe
from alasio.deploy.pip_download._link import Link, parse_links
from alasio.deploy.pip_download._specifiers import InvalidSpecifier
from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy.pip_download._utils import InvalidWheelFilename, canonicalize_name, check_requires_python
from alasio.deploy.pip_download._version import InvalidVersion, Version
from alasio.deploy.pip_download._wheel import Wheel, is_pure_wheel
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes_stream
from alasio.logger import logger

__all__ = [
    'DOWNLOAD_MODE_ALL',
    'DOWNLOAD_MODE_CURRENT',
    'DOWNLOAD_MODE_PY3_ANY',
    'DOWNLOAD_MODES',
    'DownloadMode',
    'PIP_USER_AGENT',
    'PackageIndex',
    'PypiFile',
    'WheelCandidate',
    'WheelHashError',
    'WheelInfo',
    'WheelNotFoundError',
    'select_wheels',
]

# The wheels a download asks for, see select_wheels()
DownloadMode = Literal['current', 'py3-any', 'all']

# the wheel the target interpreter installs
DOWNLOAD_MODE_CURRENT = 'current'
# every pure python wheel of python 3 (`none-any` abi and platform)
DOWNLOAD_MODE_PY3_ANY = 'py3-any'
# every wheel of the version, whatever its tags
DOWNLOAD_MODE_ALL = 'all'

DOWNLOAD_MODES = (DOWNLOAD_MODE_CURRENT, DOWNLOAD_MODE_PY3_ANY, DOWNLOAD_MODE_ALL)

# The hashes a link may carry, the strongest one the fetcher knows comes first
_HASH_PREFERENCE = ('sha256', 'sha512', 'sha384', 'sha224', 'sha1', 'md5')

# The User-Agent every request of the pip download layer sends: some PyPI
# mirrors (e.g. TUNA) answer uncommon clients, the default
# `python-httpx2/<version>` of the http client included, with a 403 rejection
# page while a package manager is served, so the fetcher presents itself as
# pip. The value is what pip 26.3.1 sends on CPython 3.14.7, the format of
# pip._internal.network.session.user_agent(); it is hard-coded on purpose: it
# is the disguise of the download layer, not a description of the
# interpreter that runs it.
PIP_USER_AGENT = (
    'pip/26.3.1 '
    '{"ci":null,"cpu":"AMD64",'
    '"implementation":{"name":"CPython","version":"3.14.7"},'
    '"installer":{"name":"pip","version":"26.3.1"},'
    '"openssl_version":"OpenSSL 3.5.7 9 Jun 2026",'
    '"python":"3.14.7",'
    '"setuptools_version":"84.0.0",'
    '"system":{"name":"Windows","release":"10"}}'
)

# The headers of every request of the pip download layer
PIP_HEADERS = {'User-Agent': PIP_USER_AGENT}


class WheelNotFoundError(ValueError):
    """
    Raised when the index of a mirror has no wheel the download asks for.

    The cases: the mirror has no index of the distribution (a 404), the index
    has no wheel of the version, or the version has no wheel that matches the
    mode of the download (`current` on a platform without a compatible wheel,
    `py3-any` on a distribution that ships compiled wheels only).
    """


class WheelHashError(ValueError):
    """
    Raised when a downloaded wheel does not match the hash of its index link.

    The bytes are not the file the index describes: nothing is written at the
    final path, and no local file is trusted for the next run.
    """


class WheelCandidate:
    """
    One wheel of an index page, the file and the link it came from.

    Attributes:
        link (Link): The link of the index page
        wheel (Wheel): The parsed filename of the link
    """

    __slots__ = ('link', 'wheel')

    def __init__(self, link, wheel):
        """
        Args:
            link (Link): The link of the index page
            wheel (Wheel): The parsed filename of the link
        """
        self.link = link
        self.wheel = wheel

    @property
    def filename(self):
        """
        Returns:
            str: Filename of the wheel
        """
        return self.wheel.filename

    def __repr__(self):
        return f'<WheelCandidate {self.filename}>'


class PackageIndex(msgspec.Struct):
    """
    One index page of a distribution: the body, the url and the parsed links.

    The body is kept as the mirror served it, byte for byte, for the caller that
    snapshots the page instead of only reading its links (the pack server caches
    the page of a version, see fetch_wheel).

    Attributes:
        url (str): Url the page was served at, the base of its relative links
        body (bytes): Body of the page, as the index served it
        links (List[Link]): The links of the page, in the order of the page
    """

    url: str
    body: bytes
    links: List[Link]


class WheelInfo(msgspec.Struct):
    """
    One wheel on the disk and the digests of its bytes.

    The digests are computed while the bytes are read or downloaded (see
    PypiFile.get_wheel()), so a caller that publishes the file or records it
    never reads it again.

    Attributes:
        file (PathStr): Path of the wheel in the destination folder
        hashes (Dict[str, str]): Lowercase hex digests of the file, hash name
            to value. 'sha256' is always there
    """

    file: PathStr
    hashes: Dict[str, str]


def _requires_python_ok(link, target):
    """
    Whether the target interpreter satisfies the `Requires-Python` of a link.

    A link that carries no value is fine, and a value that does not parse is
    taken as fine too, which is the answer of pip: a broken specifier of an
    index must not hide the file from every client.

    Args:
        link (Link): The link to check
        target (TargetPython): The interpreter the wheels are selected for

    Returns:
        bool: True when the file is usable by the target
    """
    try:
        return check_requires_python(link.requires_python, target.py_version_info)
    except InvalidSpecifier as e:
        logger.debug(
            f'Ignoring invalid Requires-Python of "{link.show_url}": {link.requires_python!r}, {e}')
        return True


def select_wheels(links, name, version, mode: DownloadMode, target=None):
    """
    Select the wheels of one version from the links of an index page.

    The filter of the links: a wheel of the distribution, of the version, that
    matches the mode, and that is not yanked (PEP 592) unless every candidate
    of the mode is yanked. The order of the answer: the tag preference of the
    target for `current` (`Wheel.support_index_min`), then the greatest build
    tag, the filename otherwise, so the answer is deterministic. `current`
    orders every wheel its interpreter can install; download() transfers the
    first of them, the one that installs.

    Args:
        links (Iterable[Link]): Links of the index page
        name (str): Distribution name, any case and separator style
        version (str): Exact version of the distribution
        mode (DownloadMode): One of DOWNLOAD_MODES
        target (TargetPython | None): The interpreter the wheels are selected
            for. Defaults to None, the running interpreter

    Returns:
        list[WheelCandidate]: The candidate wheels of the mode, most preferred
            first

    Raises:
        ValueError: If the mode is not one of DOWNLOAD_MODES
        WheelNotFoundError: If no wheel of the version matches the mode
    """
    if mode not in DOWNLOAD_MODES:
        raise ValueError(f'Invalid download mode: {mode!r}, expected one of {DOWNLOAD_MODES}')
    target = target if target is not None else TargetPython()

    dist = canonicalize_name(name)
    try:
        wanted = Version(version)
    except InvalidVersion as e:
        raise WheelNotFoundError(
            f'Invalid version of "{name}": {version!r}, {e}') from None

    # 1. the wheels of the distribution and the version
    candidates = []
    filenames = []
    for link in links:
        if not link.is_wheel:
            continue
        try:
            wheel = Wheel(link.filename)
        except InvalidWheelFilename as e:
            logger.debug(f'Ignoring a link that is not a wheel filename: {e}')
            continue
        if wheel.name != dist:
            continue
        if Version(wheel.version) != wanted:
            continue
        filenames.append(wheel.filename)
        candidates.append(WheelCandidate(link, wheel))

    # 2. the wheels the mode asks for
    if mode == DOWNLOAD_MODE_CURRENT:
        supported = target.get_unsorted_tags()
        eligible = [
            candidate for candidate in candidates
            if candidate.wheel.supported(supported) and _requires_python_ok(candidate.link, target)
        ]
    elif mode == DOWNLOAD_MODE_PY3_ANY:
        eligible = [
            candidate for candidate in candidates
            if is_pure_wheel(candidate.wheel.file_tags)
        ]
    else:
        # DOWNLOAD_MODE_ALL: every wheel of the version
        eligible = list(candidates)

    # 3. the yanked files, PEP 592: a pinned version may only have yanked
    # wheels left, and pip accepts them then too
    if mode == DOWNLOAD_MODE_ALL:
        yanked = [candidate.filename for candidate in eligible if candidate.link.is_yanked]
        if yanked:
            logger.info(f'Yanked wheels of "{name}=={version}" are kept: {", ".join(yanked)}')
    else:
        not_yanked = [candidate for candidate in eligible if not candidate.link.is_yanked]
        if not_yanked:
            eligible = not_yanked
        elif eligible:
            yanked = [candidate.filename for candidate in eligible if candidate.link.is_yanked]
            logger.warning(
                f'Every wheel of "{name}=={version}" that matches "{mode}" is yanked: '
                f'{", ".join(yanked)}')

    if not eligible:
        files = ', '.join(sorted(filenames))
        if filenames:
            raise WheelNotFoundError(
                f'No wheel of "{name}=={version}" matches "{mode}", the version has: {files}')
        raise WheelNotFoundError(f'No wheel of "{name}=={version}" in the index')

    # 4. the order of the answer
    if mode == DOWNLOAD_MODE_CURRENT:
        tags = target.get_sorted_tags()
        # The order, most preferred first: the tag preference, so a compiled
        # wheel of the platform wins over the pure python fallback; then the
        # greatest build tag, the rule of PEP 427 that pip follows (a file
        # with a build number wins over one without, and a greater number wins
        # over a smaller one); then the filename. The sort is stable, so every
        # pass ranks the files of one group of the pass above without
        # disturbing the order inside the group.
        eligible.sort(key=lambda candidate: candidate.filename)
        # () is the build tag of a file without one: it sorts below (0, ''),
        # as it does in pip
        eligible.sort(key=lambda candidate: candidate.wheel.build_tag, reverse=True)
        eligible.sort(key=lambda candidate: candidate.wheel.support_index_min(tags))
    else:
        eligible.sort(key=lambda candidate: candidate.filename)
    return eligible


def _file_digests(file, names):
    """
    The digests of a local file, every name in one read of it.

    Args:
        file (PathStr): Path of the file
        names (tuple[str, ...]): Names of the hashes, e.g. ('sha256', 'md5')

    Returns:
        dict[str, str] | None: Hash name to lowercase hex digest, None when the
            file does not exist
    """
    digests = {name: hashlib.new(name) for name in names}
    try:
        for chunk in atomic_read_bytes_stream(file):
            for digest in digests.values():
                digest.update(chunk)
    except FileNotFoundError:
        return None
    return {name: digest.hexdigest() for name, digest in digests.items()}


def _expected_hash(link):
    """
    The strongest hash a link carries.

    Args:
        link (Link): The link of the index page

    Returns:
        tuple[str, str]: (hash name, digest), ('', '') when the link carries
            none of the hashes the fetcher knows
    """
    for name in _HASH_PREFERENCE:
        value = link.hashes.get(name)
        if value:
            return name, value
    return '', ''


class PypiFile(AsyncHttpProbe):
    """
    Download the wheels of a distribution version from a PyPI simple index.

    The layout, the selection of the wheels and the checks are in the module
    docstring. The fetcher is lazy: nothing is requested until the first call
    of get_package_index(), get_wheel() or download().

    The index page is driven by the probe layer: get_package_index() and
    download() serve the page path through fetch(), so the mirror is resolved by
    the record of the machine or by a probe of the page, and a failure of the
    page the domain declares (it does not parse, or it has no wheel of the
    version) or an HTTP error leaves that mirror out of the path and falls back
    to the other candidates, one chain per group (see AsyncProbe.fallback). The
    probe of a path is the default HEAD: the page of a big distribution is
    large (the page of numpy is a few MB), so a probe of it must not transfer
    the page. The page is fetched by the work of the flow, once, on the
    selected mirror.

    The page is requested at the folder of the distribution. A caller that
    reads the published output of the pack server on a static file service
    turns on `html`: some services do not redirect a folder to its index page
    (and do not list a folder at all), so the page is requested as
    `{dist-key}/index.html`, see __init__.

    A wheel is not a path of a mirror: it is served by the host of its url (see
    get_wheel()), so its transfer goes through the http client alone.

    Attributes:
        SCENE (str): The usage domain of the pypi mirrors ('pypi')
        FAILURES (tuple): Failures that mean the mirror cannot serve the
            request: its page does not parse, or its page has no wheel of the
            version and the mode of the download
    """

    SCENE = 'pypi'
    FAILURES = (WheelNotFoundError,)

    def __init__(self, mirrors, dest, name='', client=None, target=None, html=False):
        """
        Args:
            mirrors (Mirrors | str | dict): The pypi mirrors to select from,
                see Mirrors.from_input() for the accepted forms
            dest (str): Folder the wheels are downloaded into; it is created by
                the write of a wheel (the atomic write creates the folders of
                its path), no call creates it up front
            name (str): Identity of this mirror set in the record of the
                machine, `ModEntry.pypi_record_name`. Defaults to ''
            client (httpx2.AsyncClient | AsyncHttpClient, optional): Client to
                send the requests with, or an AsyncHttpClient whose client is
                taken. Its lifetime belongs to the caller. Defaults to None, a
                client of this instance is created on the first request,
                aclose() closes it
            target (TargetPython | None): The interpreter the wheels are
                selected for. Defaults to None, the running interpreter
            html (bool): True to request the page as
                `{mirror}/{dist-key}/index.html` instead of the folder
                `{mirror}/{dist-key}/`. Defaults to False, the folder a simple
                index mirror answers (it redirects to its page). A static file
                service may not redirect a folder to its index page, so a
                caller that knows it reads the output of the pack server,
                whose page is the file `{dist-key}/index.html`, turns it on.
                The links of the page are relative to its folder either way,
                so the selection of the wheels does not depend on it
        """
        super().__init__(mirrors, name=name, client=client)
        self.dest = PathStr.new(dest)
        self.target = target if target is not None else TargetPython()
        self.html = html
        # {filename: trio.Lock}: the locks of the destination files, see
        # _file_lock (the chains of a fallback may fetch one wheel at once)
        self._locks = {}

    def _file_lock(self, file):
        """
        The lock that serializes the work on one destination file.

        The fallback of a request (AsyncProbe.fallback) runs one chain per
        group at once, and two chains can download the same wheel of the
        version into the same destination file: the lock makes the second
        chain wait and then find the file by its hash instead of transferring
        the bytes a second time and writing over it.

        Args:
            file (PathStr): Path of the destination file

        Returns:
            trio.Lock: The lock of the file, created on the first use
        """
        key = str(file)
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = trio.Lock()
        return lock

    async def probe_function(self, name, url, path):
        """
        Probe one candidate for one path: a HEAD carrying the pip User-Agent.

        The probe is the HEAD of the generic HTTP probe (a 2xx answers that
        the candidate serves the path and the probe fetches nothing, see
        AsyncHttpProbe.probe_function): the headers of the fetcher
        (PIP_HEADERS) make the probe look like the flow that follows, so a
        mirror that only serves package managers answers it the same way.

        Args:
            name (str): Candidate name, for the logs and the errors
            url (str): Base url of the candidate
            path (str): Path of the request to probe

        Returns:
            None: The probe fetched nothing, the flow requests the path itself

        Raises:
            httpx2.HTTPError: If the candidate does not answer 2xx
        """
        await self.head(url, path, headers=PIP_HEADERS)
        return None

    async def warmup(self):
        """
        Resolve the record of the machine before the first request.

        The record read is blocking sqlite IO (the mirror selected by an
        earlier flow), and the first request would otherwise pay it on the
        event loop. The probe is left to the first request on purpose: it is a
        request of the path the flow is about to use, warming it up here would
        only add a HEAD nobody asked for. Idempotent, an instance whose mirror
        was already resolved does nothing.
        """
        if self._mirror or self.mirrors.single:
            return
        name = await trio.to_thread.run_sync(self.load_record)
        if name:
            self._mirror = name

    async def download(self, name, version, mode: DownloadMode):
        """
        Download the wheels of one version to the destination folder.

        The index page of the distribution is fetched on a mirror, the wheels of
        the mode are selected from its links (see select_wheels()), and the
        selected wheels are downloaded through get_wheel() to
        `{dest}/{filename}`. `current` transfers the one wheel its interpreter
        installs, the most preferred compatible wheel; `py3-any` and `all`
        transfer every selected wheel. A file that exists and matches the hash
        of its link is skipped, the other ones are downloaded, checked against
        the hash of their link and written atomically.

        The selection and the wheel downloads run inside the work of the
        probed path, so every failure of the work is a failure of the mirror:
        a page that has no wheel of the version (WheelNotFoundError, see
        FAILURES) and a wheel download rejected with an HTTP status error (the
        mirror links files it does not serve) leave that mirror out of the
        path and fall back to the other candidates, one chain per group (see
        AsyncProbe.fetch and AsyncProbe.fallback); the mirror that serves the
        wheels is committed as the selection, and the failure that triggered
        the fallback is raised when no candidate serves the path.

        Args:
            name (str): Distribution name, e.g. 'numpy', any case and
                separator style
            version (str): Exact version, e.g. '2.1.0'
            mode (DownloadMode): DOWNLOAD_MODE_CURRENT, DOWNLOAD_MODE_PY3_ANY
                or DOWNLOAD_MODE_ALL, see select_wheels()

        Returns:
            list[PathStr]: Paths of the wheels, the order of select_wheels();
                one path for `current`

        Raises:
            ValueError: If the mode is not one of DOWNLOAD_MODES
            WheelNotFoundError: If no mirror has a wheel of the version that
                matches the mode
            WheelHashError: If a downloaded wheel does not match the hash of
                its link, no file is put at the final path
            AllMirrorsFailedError: If no mirror serves the index page
            httpx2.HTTPError: If a request fails
        """
        if mode not in DOWNLOAD_MODES:
            raise ValueError(f'Invalid download mode: {mode!r}, expected one of {DOWNLOAD_MODES}')
        dist = canonicalize_name(name)
        # the folder of the distribution, or the file of it on a static host
        # that does not redirect the folder to its index page
        path = f'/{dist}/index.html' if self.html else f'/{dist}/'

        async def work(mirror_name, url):
            index = await self._get_index_on(url, path)
            candidates = select_wheels(index.links, name, version, mode, self.target)
            if mode == DOWNLOAD_MODE_CURRENT:
                # one interpreter installs one wheel of a version: the most
                # preferred candidate is that installation, the other compatible
                # wheels of the version (e.g. the pure python fallback of a
                # compiled wheel) would never be installed, so only the first is
                # transferred
                candidates = candidates[:1]
            return [(await self.get_wheel(candidate.link.url)).file for candidate in candidates]

        return await self.fetch(path, work)

    async def _get_index_on(self, url, path):
        """
        Fetch and parse the index page of a distribution on one mirror.

        Args:
            url (str): Base url of one mirror
            path (str): Path of the page, `/{dist}/` or `/{dist}/index.html`

        Returns:
            PackageIndex: The page of the distribution on the mirror

        Raises:
            WheelNotFoundError: If the page does not parse (the mirror cannot
                serve the path)
            httpx2.HTTPError: If the request fails
        """
        page_url = f'{url}{path}'
        logger.info(f'Download index page: "{page_url}"')
        response = await self._http.get(page_url, headers=PIP_HEADERS, follow_redirects=True)
        body = response.content
        try:
            links = parse_links(body, page_url, response.headers.get('content-type', ''))
        except ValueError as e:
            # a page that does not parse (a broken JSON page, a response
            # that is not a page at all) is a page this mirror cannot serve
            raise WheelNotFoundError(
                f'The index page of "{page_url}" does not parse: {e}') from e
        return PackageIndex(page_url, body, links)

    # ------------------------------------------------------------------
    # The index page of a distribution
    # ------------------------------------------------------------------

    async def get_package_index(self, name, select=None):
        """
        Get the index page of a distribution from {mirror}/{dist-key}/.

        A fetcher built with `html=True` requests the page as
        `{mirror}/{dist-key}/index.html`, the file of a static host that does
        not redirect a folder to its index page (see __init__). The page is the
        probed path, and the probe is the default HEAD of the probe layer: the
        page of a big distribution is large (the page of numpy is a few MB), so
        the probe must not transfer it. The page itself is fetched once by the
        work below, on the selected mirror, and the redirects of the mirror are
        followed: a mirror may send `/{dist}` to `/{dist}/`, or serve its index
        below another host. The links carry the filenames, the hashes and the
        `data-*` attributes of the page, whatever the version (see
        select_wheels() for the filter).

        Args:
            name (str): Distribution name, any case and separator style
            select (Callable, optional): The step of a flow that asks a
                question about the page, `select(index)`, run inside the probe:
                its answer is the answer of this call, and a failure of it is a
                failure of the mirror, so the mirror is left out of the path
                and the fallback tries the other candidates. Defaults to None,
                the page itself

        Returns:
            PackageIndex | Any: The page, or the answer of select()

        Raises:
            WheelNotFoundError: If the served page does not parse (the mirror
                is left out of the path and the fallback tries the others)
            httpx2.HTTPError: If the request fails (a 404 is the answer of the
                mirror for a distribution it has no index of)
            AllMirrorsFailedError: If no mirror is usable
        """
        dist = canonicalize_name(name)
        # the folder of the distribution, or the file of it on a static host
        # that does not redirect the folder to its index page
        path = f'/{dist}/index.html' if self.html else f'/{dist}/'

        async def work(mirror_name, url):
            index = await self._get_index_on(url, path)
            return index if select is None else select(index)

        return await self.fetch(path, work)

    # ------------------------------------------------------------------
    # One wheel of a page
    # ------------------------------------------------------------------

    async def get_wheel(self, url):
        """
        Download one wheel to the destination folder, with the digests of its bytes.

        The url is the one of the link of an index page, its fragment included
        (`#sha256=...`): the file is requested at the url without the fragment,
        and the hash of the fragment is the check of the bytes. The url is used
        as it is, not resolved against the mirror: a page may point at a files
        host of its own (files.pythonhosted.org).

        The transfer does not go through the probe layer: a wheel is served by
        the host of its url, not by the mirror that listed it, so there is no
        path of the mirror to probe. The mirror was selected by
        get_package_index() (its page listed the file), and a transport error
        of the transfer is retried by the http client.

        A file that is already in the destination folder and matches the hash
        of its link is kept as it is, no request is made. A link without a
        hash has nothing to check against, the local file is trusted: the
        first download is the authority (TOFU).

        The destination folder is not created here: the atomic write of the
        file creates the folders of its path when they do not exist.

        Args:
            url (str): Absolute url of the wheel, the fragment of the link
                included

        Returns:
            WheelInfo: The wheel at {dest}/{filename} and the digests of its
                bytes. The sha256 is always computed, the pip index the pack
                server publishes links every wheel with its `#sha256=`; the
                digest of the hash of the link is computed in the same read or
                download, so no caller reads the file again

        Raises:
            WheelHashError: If the downloaded bytes do not match the hash of
                their link, no file is put at the final path
            httpx2.HTTPError: If the request fails
        """
        link = Link(url)
        file = self.dest.joinpath(link.filename)
        async with self._file_lock(file):
            return await self._download_wheel(link, file)

    async def _download_wheel(self, link, file):
        """
        Download one wheel into its destination file, the body of get_wheel()
        under the lock of the file.

        Args:
            link (Link): Link of the wheel on the index page
            file (PathStr): Path of the destination file

        Returns:
            WheelInfo: The wheel at the file and the digests of its bytes

        Raises:
            WheelHashError: If the downloaded bytes do not match the hash of
                the link, no file is put at the final path
            httpx2.HTTPError: If the request fails
        """
        sha_name, sha_value = _expected_hash(link)
        names = ('sha256',) if sha_name in ('', 'sha256') else ('sha256', sha_name)
        hashes = await trio.to_thread.run_sync(_file_digests, file, names)
        if hashes is not None and (not sha_name or hashes[sha_name] == sha_value):
            logger.info(f'Wheel exists, skipped: "{file}"')
            return WheelInfo(file, hashes)

        source = link.url_without_fragment
        logger.info(f'Download wheel: "{source}" -> "{file}"')
        # the bytes are collected in memory and written in a worker thread: a
        # wheel of the dependencies of this project is a few MB, and the write
        # of a file must not block the event loop
        collected = []
        computed = {}

        async def consume(response):
            # every digest is fed in the same pass of the bytes: a second read
            # of the file for another hash would cost another transfer
            digests = {name: hashlib.new(name) for name in names}
            chunks = []
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
                for digest in digests.values():
                    digest.update(chunk)
            values = {name: digest.hexdigest() for name, digest in digests.items()}
            if sha_name and values[sha_name] != sha_value:
                raise WheelHashError(
                    f'Hash of "{source}" does not match the index: '
                    f'{values[sha_name]} != {sha_value}')
            # the buffer is local until the transfer completes: a failed
            # attempt leaves nothing behind for the retry
            collected.clear()
            collected.extend(chunks)
            computed.update(values)

        # a transport error of the transfer is retried as a whole by the http
        # client, the chunks of a failed attempt are dropped with it; the
        # redirects of the files host (a CDN, another host) are followed
        await self._http.stream(source, consume, headers=PIP_HEADERS, follow_redirects=True)
        await trio.to_thread.run_sync(file.atomic_write, b''.join(collected))
        return WheelInfo(file, computed)

    async def get_metadata(self, url, expected=''):
        """
        Download the PEP 658 metadata file of a wheel.

        The file is the `METADATA` of the wheel served next to it
        (`{wheel_url}.metadata`), so a caller that only needs the headers of a
        distribution, e.g. its `Requires-Dist` lines, downloads a few KB
        instead of the whole wheel. Nothing is written: the bytes are returned.

        The transfer does not go through the probe layer either, for the same
        reason as get_wheel(): a file is served by the host of its url.

        Args:
            url (str): Url of the metadata file, the `#sha256=` fragment of
                the link included, see Link.metadata_url
            expected (str): sha256 hex the index declares for the file, '' when
                it declares none (TOFU, like a link without a hash)

        Returns:
            bytes: Content of the metadata file

        Raises:
            WheelHashError: If the bytes do not match the declared sha256
            httpx2.HTTPError: If the request fails
        """
        logger.info(f'Download metadata: "{url.split("#", 1)[0]}"')
        return await self.get_bytes(url, expected)

    async def get_bytes(self, url, expected=''):
        """
        Download one file into memory, checked against a digest of its link.

        A caller that only needs part of a file reads it here instead of
        get_wheel(): the index files of a distribution that publishes no PEP 658
        metadata, where the METADATA of a wheel has to be read out of the wheel
        itself, are one case. Nothing is written to the disk, so there is no
        temporary file to clean up.

        Args:
            url (str): Absolute url of the file, the fragment of its link
                included (`#sha256=...`)
            expected (str): sha256 hex the index declares for the file, '' when
                it declares none (TOFU, like a link without a hash). The
                fragment of the url is read the same way when it carries a
                sha256 and this value is ''

        Returns:
            bytes: Content of the file

        Raises:
            WheelHashError: If the bytes do not match the declared sha256
            httpx2.HTTPError: If the request fails
        """
        link = Link(url)
        source = link.url_without_fragment
        digest_name, digest_value = _expected_hash(link)
        if not expected and digest_name == 'sha256':
            expected = digest_value
        collected = []

        async def consume(response):
            digest = hashlib.sha256()
            chunks = []
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
                digest.update(chunk)
            value = digest.hexdigest()
            if expected and value != expected:
                raise WheelHashError(
                    f'Hash of "{source}" does not match the index: {value} != {expected}')
            # the buffer is local until the transfer completes: a failed
            # attempt leaves nothing behind for the retry
            collected.clear()
            collected.extend(chunks)

        await self._http.stream(source, consume, headers=PIP_HEADERS, follow_redirects=True)
        return b''.join(collected)
