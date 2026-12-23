"""
Fetch the wheels of a distribution version from a PyPI simple index.

A repo of the pack server builds the packs of its python dependencies and
publishes the wheels of the provided ones, the wheels of a name are fetched for
one of the two jobs only: this module downloads them from the PyPI simple
index (PEP 503) of the pin into the cache folder of its version:

    {workspace}/.wheel_cache/{distribution}/{version}/index.html   the index page
    {workspace}/.wheel_cache/{distribution}/{version}/{filename}.whl   the wheels

The fetch is the shared wheel fetcher of the deploy domain,
`alasio.deploy.pip_download.pypi_file.PypiFile` (the ported pip helpers parse the page,
select the wheel of a version for a mode, check the bytes against the hash of
their index link and write the file atomically), and this class is the release
side of it. A run of the pack server is repeated on the same workspace, so the
network is spent once and the local files answer the next runs:

- links reads the index page from `index.html` when the snapshot is there, and
  requests the page once when it is not: the page of a distribution is the
  slowest request of the flow and the one that changes least. The snapshot
  lives in the folder of the version, so every version of the window keeps its
  own, see the cache layout. It is a cached property: the page of a run is
  parsed once and shared by its fetches;
- get_wheel() keeps the local file that matches the hash of its index link and
  downloads the one that does not;
- fetch_async(mode) is the two steps: the page, the wheels of the version the
  mode asks for, a few transfers at a time (FETCH_CONCURRENT).

A local file that does not match the page is a mismatch of two caches of an
earlier run, and a mismatch does not say which side is stale: the page may
describe a file the index replaced under the same name, or the file may be the
half written leftover of a killed run. The page is downloaded again (once per
instance, at most) and every wheel of the fetch is checked against it again,
the ones checked before the download included: a file that matched the old page
says nothing about the new one. The parsed page and its snapshot are dropped in
fetch_async(), so the second round reads the page from the index again. A wheel
that still does not match after the new page is a source error and is raised.

The modes are the ones of the shared fetcher, see select_wheels():

- DOWNLOAD_MODE_PY3_ANY is the pure python wheel of python3, the only wheel a
  pack build can encode (the abi and the platform tag of the file are
  `none-any`): the input of the dependency packs, one file per version;
- DOWNLOAD_MODE_ALL is every wheel of the version: the files of a provided
  pin, one per platform, the client installs the one of its platform. A
  wheel_filter of the fetcher keeps only the wheels of the Python versions and
  systems the config selects, see
  alasio.deploy_dev.pack_server.wheel_filter.WheelFilter; without one every
  wheel of the version is downloaded.

The distribution name is normalized with PEP 503 for the index url, the same
dist-key the pack folders use, see parse_dep.normalize_name.

The fetch runs on the event loop of the shared fetcher (trio):
fetch_async() is the entry of a caller that runs on a loop, like RepoWheel. A
fetcher is closed by its caller, see aclose(): the instance keeps the client
and the page of its version for as many fetches as the caller makes.

Usage:
    from alasio.deploy.pip_download.pypi_file import DOWNLOAD_MODE_ALL, DOWNLOAD_MODE_PY3_ANY
    from alasio.deploy_dev.pack_server.fetch_wheel import WheelFetcher

    folder = env.PROJECT_ROOT.joinpath('pack').joinpath('Author_Repo_master') \
        .joinpath('.wheel_cache').joinpath('httpx').joinpath('0.28.1')
    fetcher = WheelFetcher(folder, 'https://pypi.org/simple', 'httpx', '0.28.1')
    try:
        file = (await fetcher.fetch_async(DOWNLOAD_MODE_PY3_ANY))[0]
        files = await fetcher.fetch_async(DOWNLOAD_MODE_ALL)
    finally:
        await fetcher.aclose()
"""

import httpx2
import trio

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy.httpclient.probe_mirrors import Mirrors
from alasio.deploy.pip_download._link import parse_links
from alasio.deploy.pip_download._utils import canonicalize_name
from alasio.deploy.pip_download.pypi_file import (
    DOWNLOAD_MODE_ALL, DownloadMode, PypiFile, WheelHashError, WheelInfo, WheelNotFoundError, select_wheels
)
from alasio.ext.cache import cached_property, cached_property_async
from alasio.ext.path import PathStr
from alasio.logger import logger

__all__ = [
    'WheelFetcher',
    'WheelHashError',
    'WheelInfo',
    'WheelNotFoundError',
    'create_client',
]

# the snapshot of the index page of a version, in the folder of the version. The
# body is kept as the index served it, byte for byte, see WheelFetcher.links
INDEX_FILE = 'index.html'

# the content type of a PEP 691 JSON page: the snapshot keeps the body only, so
# a page is told from an HTML one by its first character, see WheelFetcher.links
JSON_PAGE = 'application/vnd.pypi.simple.v1+json'

# Transfers in flight of one version. A page of a compiled dependency lists tens
# of wheels (one per platform and interpreter, 46 for av, 126 for multidict),
# and the files of a release are served by one host: one transfer at a time
# spends the run on the round trips rather than on the bytes. Measured on a
# consumer link, the same version of multidict takes 76s at 1, 16s at 4, 3~13s
# at 8 and 10~12s at 16/12, so 8 is where the round trips stop being the cost
# and the mirror starts being throttled.
#
# The memory of a burst is bounded by the wheels in flight, and a wheel is
# buffered in memory before it is written (see PypiFile.get_wheel): the worst
# version of the real repo is av, 46 wheels of up to 42 MiB, so 8 transfers can
# hold a few hundred MB for the seconds a group of large files takes. A wheel
# of a pure python dependency is one small file, where the mode is
# DOWNLOAD_MODE_PY3_ANY.
FETCH_CONCURRENT = 8


def create_client(proxy=''):
    """
    Create the http client the wheel fetches of one step are sent with.

    A fetcher takes any client (see WheelFetcher.__init__), so the route and the
    lifetime of the requests are decided by the caller: a step of the pack
    server builds one client and hands it to every fetcher of the step, so the
    versions of the window reuse the connections of that client instead of
    opening a connection pool each.

    The environment of the user is ignored, the rule of the clients of the
    deploy domain (see AsyncHttpClient.create_client): the proxy is the one the
    operator configured (PackRepoModel.Env), never the one a proxy tool left in
    the environment of the process.

    Args:
        proxy (str): Proxy url the requests are routed through, e.g.
            'http://127.0.0.1:7890' or 'socks5://127.0.0.1:7890'. Defaults to
            '', a direct connection

    Returns:
        httpx2.AsyncClient: The client, its requests go out directly or through
            the proxy. Nothing is connected by the creation, the first request
            of the client opens the connection
    """
    if not proxy:
        # the factory of the domain: the same trust_env=False without a proxy
        return AsyncHttpClient.create_client()
    return httpx2.AsyncClient(trust_env=False, proxy=proxy)


class WheelFetcher:
    """
    Fetch the wheels of one distribution version from its PyPI simple index.

    The layout, the cache of the index page and the modes are in the module
    docstring. The fetch is lazy: nothing is requested until fetch_async().
    """

    def __init__(self, folder, mirrors, name, version, client=None, wheel_filter=None):
        """
        Args:
            folder (str): Folder of the version in the cache,
                {workspace}/.wheel_cache/{name}/{version}: the index page and
                the wheels are written into it. The atomic writes create the
                folder when it does not exist
            mirrors (Mirrors | str | dict): The PyPI simple index (PEP 503)
                mirrors to fetch from, see Mirrors.from_input() for the
                accepted forms: a single url, name to url, group to mirrors,
                and the flat/nested mix. The release side passes the one index
                of the pin, so no probe selects between candidates
            name (str): Distribution name, e.g. 'httpx', the name a dependency
                file writes. Normalized with PEP 503 for the index url
            version (str): Exact version of the distribution, e.g. '0.28.1',
                the version string a dependency file pins
            client (httpx2.AsyncClient | AsyncHttpClient, optional): Client to
                send the requests with, or an AsyncHttpClient whose client is
                taken (independent fetchers can share one client, see
                AsyncHttpClient). The lifetime of an injected client belongs to
                the caller (this class never closes it). Defaults to None, a
                client of the fetcher is created on the first request and
                closed by aclose()
            wheel_filter (WheelFilter, optional): Restriction on the wheels of
                DOWNLOAD_MODE_ALL, see
                alasio.deploy_dev.pack_server.wheel_filter.WheelFilter. None
                downloads every wheel of the version
        """
        self.folder = PathStr.new(folder)
        self.mirrors = Mirrors.from_input(mirrors)
        self.name = name
        self.version = version
        self.client = client
        self.wheel_filter = wheel_filter
        # the shared fetcher of the version folder: the index page, the wheels
        # and their checks are its work, see PypiFile
        self.pypi = PypiFile(self.mirrors, self.folder, client=client)
        # whether the index page was downloaded again in this instance, the page
        # of a version is downloaded at most once, see fetch_async()
        self._page_reloaded = False

    @cached_property
    def index_file(self):
        """
        The snapshot of the index page of the version.

        Returns:
            PathStr: {folder}/index.html, the body the index served
        """
        return self.folder.joinpath(INDEX_FILE)

    @cached_property
    def page_url(self):
        """
        The url of the index page of the distribution.

        The base is the first index of the mirrors: the release side gives one
        index per pin, so the snapshot of an earlier run is parsed against the
        same base the page was served at. It is the base of the relative links
        of the page, see parse_links().

        Returns:
            str: {index}/{dist-key}/, e.g. 'https://pypi.org/simple/httpx/'
        """
        return f'{next(iter(self.mirrors.urls.values()))}/{canonicalize_name(self.name)}/'

    @cached_property
    def mirrors_text(self):
        """
        The mirror set as the logs print it: the urls it fetches from, in the
        declared order, a set of one url prints that url alone

        Returns:
            str: The urls of the candidate mirrors
        """
        return ', '.join(dict.fromkeys(self.mirrors.urls.values()))

    async def aclose(self):
        """
        Close the http client of the fetcher, the injected one is left open.

        A fetcher serves as many fetches as the caller makes (the modes of a
        version share one page), so its lifetime belongs to the caller.
        """
        await self.pypi.aclose()

    # ------------------------------------------------------------------
    # The index page of the version
    # ------------------------------------------------------------------

    @cached_property_async
    async def links(self):
        """
        The links of the index page of the distribution, parsed once.

        The snapshot of an earlier run answers when it is there: the page is a
        file of the cache like the wheels, and a run over an up to date
        workspace makes no request for it. A snapshot that does not parse is
        downloaded again, and the page is written to the snapshot when it comes
        from the index. The body is kept only, the content type of the response
        is not stored: a PEP 691 JSON page is told from an HTML one by its
        first character, the object a JSON page starts with.

        The value is a cached property: the page of a run is parsed once and
        shared by its fetches, and a mismatch of the wheels drops it, see
        fetch_async().

        Returns:
            list[Link]: The links of the page, in the order of the page

        Raises:
            WheelNotFoundError: If the index has no page of the distribution (a
                404), or the served page does not parse
            httpx2.HTTPError: If the request fails
            AllMirrorsFailedError: If no mirror is usable
        """
        try:
            body = self.index_file.atomic_read_bytes()
        except FileNotFoundError:
            return await self._download_index()
        content_type = JSON_PAGE if body.lstrip()[:1] == b'{' else ''
        try:
            return parse_links(body, self.page_url, content_type)
        except ValueError as e:
            # the snapshot is a cache: a body that does not parse is dropped
            # and the page is requested, no run is failed by a broken cache
            logger.warning(f'The index snapshot does not parse, downloaded again: "{self.index_file}", {e}')
        return await self._download_index()

    async def _download_index(self):
        """
        Request the index page, write it to the snapshot and read its links.

        The page is the one of the shared fetcher: the request, the probe of
        the mirror and the parse are its work, see PypiFile.get_package_index().

        Returns:
            list[Link]: The links of the page

        Raises:
            WheelNotFoundError: If the index has no page of the distribution (a
                404), or the served page does not parse
            httpx2.HTTPError: If the request fails
        """
        try:
            index = await self.pypi.get_package_index(self.name)
        except httpx2.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise WheelNotFoundError(f'No index of "{self.name}" in "{self.mirrors_text}"') from None
            raise
        logger.debug(f'Index page of "{self.name}": "{index.url}" -> "{self.index_file}"')
        self.index_file.atomic_write(index.body)
        return index.links

    # ------------------------------------------------------------------
    # The wheels of the version
    # ------------------------------------------------------------------

    async def fetch_async(self, mode: DownloadMode):
        """
        Fetch the wheels of the version that match a mode.

        The mode is the caller's decision, there is no default: a pack build
        asks DOWNLOAD_MODE_PY3_ANY, the pip index of the repo asks
        DOWNLOAD_MODE_ALL (see RepoWheel).

        The page is read (or downloaded) once, the wheels of the mode are
        selected from its links and fetched a few at a time, see
        _fetch_wheels().

        A wheel that does not match the page is a mismatch of two caches, see
        the module docstring: the cached links are dropped with the snapshot
        and the round starts again, so the page is downloaded again and every
        wheel of the mode is checked against the new page, the wheels fetched
        before it included. The page is downloaded at most once per instance:
        a wheel that does not match the new page is a failure.

        Args:
            mode: DOWNLOAD_MODE_PY3_ANY (the pure python wheel, the pack build)
            or DOWNLOAD_MODE_ALL (every wheel of the version, the
                pip index)

        Returns:
            list[WheelInfo]: The wheels, in the order of the page

        Raises:
            ValueError: If the mode is not one of DOWNLOAD_MODES
            WheelNotFoundError: If the index has no page of the distribution,
                the page has no wheel of the version that matches the mode, or
                the page downloaded again has no wheel of the mode
            WheelHashError: If a downloaded wheel does not match the hash of its
                link, the page was downloaded again already
            httpx2.HTTPError: If a request fails
            AllMirrorsFailedError: If no mirror is usable
        """
        for _ in range(2):
            candidates = select_wheels(await self.links, self.name, self.version, mode)
            candidates = self._filter_candidates(candidates, mode)
            try:
                files = await self._fetch_wheels(candidates)
            except WheelHashError:
                if self._page_reloaded:
                    raise
                # the page and the files are the caches of an earlier run: the
                # parsed page and the snapshot are dropped, so the next round
                # downloads the page and checks every wheel against it
                self._page_reloaded = True
                logger.warning(f'The wheels do not match the index snapshot, downloaded again: "{self.index_file}"')
                cached_property_async.pop(self, 'links')
                self.index_file.atomic_remove()
                continue
            return files

    def _filter_candidates(self, candidates, mode):
        """
        Keep the wheels of one version the configured filter accepts.

        The filter applies to DOWNLOAD_MODE_ALL, the provided wheels of a repo;
        the other modes select a single pure python wheel or the one wheel of
        an interpreter and are left to their own selection. A filtered version
        without any usable wheel is refused like a version with no wheel of the
        mode at all.

        Args:
            candidates (list[WheelCandidate]): Wheels of the version, see
                select_wheels()
            mode (DownloadMode): The mode of the fetch

        Returns:
            list[WheelCandidate]: The wheels to download

        Raises:
            WheelNotFoundError: If the filter excludes every wheel of the mode
        """
        if self.wheel_filter is None or mode != DOWNLOAD_MODE_ALL:
            return candidates
        selected = [
            candidate for candidate in candidates
            if self.wheel_filter.matches(candidate.wheel)
        ]
        if not selected:
            files = ', '.join(candidate.filename for candidate in candidates)
            raise WheelNotFoundError(
                f'No wheel of "{self.name}=={self.version}" matches the configured '
                f'wheel filter, the version has: {files}')
        return selected

    async def _fetch_wheels(self, candidates):
        """
        Download the wheels of one version, a few transfers in flight.

        The wheels of a compiled dependency are one file per platform and
        interpreter, all served by the same host: the transfers overlap up to
        FETCH_CONCURRENT, so the run spends the bytes of the release instead of
        one round trip per file. A file that is already in the cache folder is
        answered by get_wheel() without a request, so a burst over a warm cache
        costs the hash of its files only.

        The whole burst runs: a failure does not cancel the transfers in flight.
        A wheel that does not match the page makes fetch_async reload the page
        and check every wheel of the version again, and the files the burst did
        fetch are then the ones the new page keeps, so the transfers of the
        failed round are not wasted. The failure raised is the one of the first
        wheel of the page, not the one that happened to fail first, so a run
        fails with the same error whatever order the transfers complete in. It
        is raised as it is, never wrapped in the exception group of the nursery.

        The answer is in the order of the candidates, whatever the order the
        transfers complete in: the caller publishes the wheels in that order.

        Args:
            candidates (list[WheelCandidate]): Wheels of the version, most
                preferred first, see select_wheels()

        Returns:
            list[WheelInfo]: The wheels, in the order of the candidates

        Raises:
            WheelHashError: If a downloaded wheel does not match the hash of
                its link
            httpx2.HTTPError: If a request fails
            OSError: If a wheel cannot be written
        """
        # (index of the candidate, wheel) of the transfers that answered. The
        # result is sorted by the index below, so the order of the list is the
        # order of the candidates whatever order the transfers complete in
        fetched = []
        failures = []
        limiter = trio.CapacityLimiter(FETCH_CONCURRENT)
        async with trio.open_nursery() as nursery:
            async def fetch(index, candidate):
                try:
                    async with limiter:
                        wheel = await self.pypi.get_wheel(candidate.link.url)
                        fetched.append((index, wheel))
                except Exception as e:
                    # trio.Cancelled is a BaseException: the cancellation of the
                    # step is not a failure of the file it interrupted
                    failures.append((index, e))

            for index, candidate in enumerate(candidates):
                nursery.start_soon(fetch, index, candidate)
        if failures:
            _, failure = min(failures, key=lambda item: item[0])
            raise failure
        # every candidate must answer with a wheel: a hole here would be
        # published as a version that misses a file, and nothing downstream can
        # tell a missing wheel from a platform the release does not ship
        files = [wheel for _, wheel in sorted(fetched)]
        if len(files) != len(candidates):
            raise RuntimeError(
                f'Fetched {len(files)} of {len(candidates)} wheels of '
                f'"{self.name}=={self.version}", the version is incomplete')
        if any(wheel is None for wheel in files):
            raise RuntimeError(
                f'Empty answer of a wheel transfer of "{self.name}=={self.version}"')
        return files
