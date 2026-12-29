"""
Fetch the page of a GitHub Issue or pull request and download its attachments.

The collection CI reads the texts of a thread over the GitHub API, but the
anonymous API is limited by a small hourly quota. This module reads the page
html with the http client of the deploy domain instead (the parsers of the
page layouts live in `issue_html.py`), so a local user or a script without a
token can still collect the attachments of a thread.

`IssueDownloader` is a `CommentDownloader`: it shares the http client and the
request limiter of the attachments, and it downloads the attachments of one
thread in the single nursery of `CommentDownloader.download(texts)`.
`download_issue()` also writes the raw data of every fetched page (the
embedded JSON of a page, or its html when it embeds none) into the working
directory, one file per page.
"""
import re

import httpx2
import msgspec
import trio
from yarl import URL

from alasio.collection.comment.attachment import MAX_CONCURRENT
from alasio.collection.comment.downloader import CommentDownloader
from alasio.collection.comment.issue_html import (
    GITHUB_HOST, IssueError, IssuePage, IssueParseError, IssueThread, extract_embedded_data, parse_issue_payload,
    parse_pull_page
)
from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.ext.path.atomic import atomic_write
from alasio.logger import logger

# Path segment of a kind of thread
KIND_PATHS = {'issue': 'issues', 'pull': 'pull'}

# Accept header of every page request: the Issue json is read from the html
ACCEPT_HTML = 'text/html,application/xhtml+xml'

# Redirects of one page fetch
MAX_REDIRECTS = 5
# Size of one page response; a larger page is refused
MAX_PAGE_BYTES = 8 * 1024 * 1024
# Pages of the hidden timeline items of a pull request
MAX_TIMELINE_PAGES = 32

# Statuses of a page redirect followed by hand
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Components of a GitHub url
OWNER_PATTERN = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$')
REPO_PATTERN = re.compile(r'^[A-Za-z0-9._-]+$')
NUMBER_PATTERN = re.compile(r'^[1-9][0-9]*$')


class IssueUrlError(IssueError, ValueError):
    """
    Raised when a url is not an Issue or pull request url of GitHub.
    """


class IssueNotFound(IssueError):
    """
    Raised when the Issue or pull request page does not exist (http 404).
    """


class IssueTooLarge(IssueError):
    """
    Raised when a page response is larger than the byte limit of the fetch.
    """


class IssueRedirectError(IssueError):
    """
    Raised when a page redirect is refused: too many hops, a target outside
    github.com, or a final url that is not an Issue or pull request page.
    """


class IssueRef(msgspec.Struct):
    """
    A validated url of a GitHub Issue or pull request.

    Attributes:
        owner (str): Owner of the repository
        repo (str): Name of the repository
        number (int): Number of the Issue or pull request
        kind (str): 'issue' or 'pull'
    """
    owner: str
    repo: str
    number: int
    kind: str

    @property
    def path(self):
        """
        Returns:
            str: Path segment of the kind, 'issues' or 'pull'
        """
        return KIND_PATHS[self.kind]

    @property
    def url(self):
        """
        Returns:
            str: Canonical url of the thread
        """
        return f'https://{GITHUB_HOST}/{self.owner}/{self.repo}/{self.path}/{self.number}'

    def __str__(self):
        return self.url

    @classmethod
    def parse(cls, url):
        """
        Parse and validate an Issue or pull request url.

        Only `https://github.com/{owner}/{repo}/(issues|pull)/{N}` is accepted:
        `http` is normalized to `https`, the sub path, query and fragment are
        ignored. Credentials, an explicit port and any other host are refused.

        Args:
            url (str): Url of an Issue or pull request

        Returns:
            IssueRef: The parsed reference

        Raises:
            IssueUrlError: If the url is not an Issue or pull request url of
                GitHub
        """
        if not isinstance(url, str):
            raise IssueUrlError(f'Issue URL must be a string, got {type(url).__name__}')
        try:
            parsed = URL(url)
        except ValueError as e:
            raise IssueUrlError(f'Issue URL is invalid: "{url}": {e}') from None
        if parsed.scheme not in ('http', 'https'):
            raise IssueUrlError(f'Issue URL must use http(s): "{url}"')
        if parsed.raw_user is not None or parsed.raw_password is not None or '@' in parsed.raw_authority:
            raise IssueUrlError(f'Issue URL must not carry credentials: "{url}"')
        if parsed.explicit_port is not None:
            raise IssueUrlError(f'Issue URL must not name a port: "{url}"')
        if (parsed.host or '') != GITHUB_HOST:
            raise IssueUrlError(f'Issue URL host is not {GITHUB_HOST}: "{url}"')
        segments = [segment for segment in parsed.path.split('/') if segment]
        if len(segments) < 4:
            raise IssueUrlError(f'Issue URL has no issue or pull request path: "{url}"')
        if any(segment in ('.', '..') for segment in segments):
            raise IssueUrlError(f'Issue URL has an empty or relative path segment: "{url}"')
        owner, repo, kind_path, number = segments[0], segments[1], segments[2], segments[3]
        if kind_path not in ('issues', 'pull'):
            raise IssueUrlError(f'Issue URL is not an issue or pull request url: "{url}"')
        if not OWNER_PATTERN.match(owner):
            raise IssueUrlError(f'Issue URL has an invalid owner: "{url}"')
        if not REPO_PATTERN.match(repo) or repo in ('.', '..'):
            raise IssueUrlError(f'Issue URL has an invalid repository name: "{url}"')
        if not NUMBER_PATTERN.match(number):
            raise IssueUrlError(f'Issue URL has an invalid number: "{url}"')
        kind = 'issue' if kind_path == 'issues' else 'pull'
        return cls(owner=owner, repo=repo, number=int(number), kind=kind)


def _page_payload(html_text, url):
    """
    Build the raw data of one fetched page.

    A page that embeds the `react-app.embeddedData` payload is kept as the raw
    JSON text of the script; a page without it (a `timeline_more_items`
    fragment of a pull request, which is pure html data without scripts,
    styles or links) is kept as the raw html.

    Args:
        html_text (str): Html of the page
        url (str): Url of the page after its redirects

    Returns:
        IssuePage: Raw payload of the page
    """
    try:
        data = extract_embedded_data(html_text)
    except IssueParseError:
        return IssuePage(url=url, kind='html', content=html_text)
    return IssuePage(url=url, kind='json', content=data.raw_json)


class IssueClient:
    """
    Read an Issue or pull request page and parse it into an `IssueThread`.

    The client fetches the page html with the `AsyncHttpClient` of the deploy
    domain, follows the redirects by hand (issue and pull request urls may
    redirect to each other, and a renamed repository redirects to its new
    path), and parses the result with the parsers of `issue_html.py`. The token
    is sent to `github.com` only.

    Attributes:
        client (AsyncHttpClient): Client the page requests run on
        token (str | None): Token sent to `github.com` only, None for an
            anonymous fetch
        max_page_bytes (int): Limit of one page response in bytes
        max_redirects (int): Maximum number of redirects of one fetch
        max_timeline_pages (int): Maximum number of timeline fragments of a
            pull request
    """

    def __init__(self, client=None, token=None, max_page_bytes=MAX_PAGE_BYTES,
                 max_redirects=MAX_REDIRECTS, max_timeline_pages=MAX_TIMELINE_PAGES):
        """
        Args:
            client (AsyncHttpClient, optional): Client the requests run on; a
                client created here is closed by aclose(), an injected one
                belongs to the caller. Defaults to None.
            token (str, optional): Token of the run, sent to `github.com` only.
                Defaults to None: anonymous fetch.
            max_page_bytes (int): Limit of one page response in bytes.
                Defaults to MAX_PAGE_BYTES.
            max_redirects (int): Maximum number of redirects of one fetch.
                Defaults to MAX_REDIRECTS.
            max_timeline_pages (int): Maximum number of timeline fragments of
                a pull request. Defaults to MAX_TIMELINE_PAGES.

        Raises:
            ValueError: If a limit is not a valid number
        """
        if isinstance(max_page_bytes, bool) or not isinstance(max_page_bytes, int) or max_page_bytes < 1:
            raise ValueError(f'max_page_bytes must be a positive integer, got {max_page_bytes!r}')
        if isinstance(max_redirects, bool) or not isinstance(max_redirects, int) or max_redirects < 0:
            raise ValueError(f'max_redirects must be a non-negative integer, got {max_redirects!r}')
        if isinstance(max_timeline_pages, bool) or not isinstance(max_timeline_pages, int) \
                or max_timeline_pages < 0:
            raise ValueError(
                f'max_timeline_pages must be a non-negative integer, got {max_timeline_pages!r}')
        self.client = client if client is not None else AsyncHttpClient()
        self._own_client = client is None
        self.token = token
        self.max_page_bytes = max_page_bytes
        self.max_redirects = max_redirects
        self.max_timeline_pages = max_timeline_pages

    def __repr__(self):
        return f'{self.__class__.__name__}(max_page_bytes={self.max_page_bytes})'

    async def __aenter__(self):
        """
        Returns:
            IssueClient: This client
        """
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        """
        Close the client created by this instance, see aclose().

        Args:
            exc_type: Type of the exception that left the context, or None
            exc_value: Exception that left the context, or None
            traceback: Traceback of the exception, or None
        """
        await self.aclose()

    async def aclose(self):
        """
        Close the http client when this instance created it.

        An injected client belongs to the caller and is left alone. Closing is
        idempotent.
        """
        if self._own_client:
            await self.client.aclose()

    def _headers(self, url):
        """
        Build the headers of one page request.

        The token is sent to `github.com` only; the page is always requested as
        html, the Issue json is read from the embedded script of the page.

        Args:
            url (str): Url of the request

        Returns:
            dict[str, str]: Headers of the request
        """
        headers = {'Accept': ACCEPT_HTML}
        if self.token and URL(url).host == GITHUB_HOST:
            headers['Authorization'] = f'Bearer {self.token}'
        return headers

    def _resolve_location(self, current, location):
        """
        Resolve and validate one redirect target of a page fetch.

        Args:
            current (str): Url of the request that answered the redirect
            location (str): Location header of the response

        Returns:
            str: Absolute url of the redirect target

        Raises:
            IssueRedirectError: If the location is invalid, or the target is
                not an https url of github.com
        """
        try:
            url = URL(current).join(URL(location))
        except ValueError as e:
            raise IssueRedirectError(
                f'Issue page redirect has an invalid location: "{location}": {e}') from None
        if url.scheme != 'https':
            raise IssueRedirectError(f'Issue page redirect must stay on https: "{location}"')
        if url.raw_user is not None or url.raw_password is not None or '@' in url.raw_authority:
            raise IssueRedirectError(f'Issue page redirect must not carry credentials: "{url}"')
        if url.host != GITHUB_HOST:
            raise IssueRedirectError(
                f'Issue page redirect must stay on {GITHUB_HOST}: "{url}"')
        return str(url)

    async def _get(self, url):
        """
        Fetch one page, following its redirects by hand.

        Every hop runs through `AsyncHttpClient.retry()` around a single shot
        `stream_once()`: a transport error is retried by the client, a status
        is the answer of the server. The body is read chunk by chunk under the
        `max_page_bytes` limit.

        Args:
            url (str): Url of the page

        Returns:
            tuple[yarl.URL, bytes]: Final url of the page and its body

        Raises:
            IssueNotFound: If the page answers 404
            IssueTooLarge: If the body is larger than max_page_bytes
            IssueRedirectError: If the redirect chain is refused
            IssueError: If the status cannot be used or the transfer failed on
                every attempt
        """
        current = url
        logger.info(f'Fetch issue page: "{url}"')
        for hop in range(self.max_redirects + 1):
            headers = self._headers(current)
            fetched = None

            async def consume(response):
                """
                Stream the body of a 200 response into memory under the size
                limit.

                Args:
                    response (httpx2.Response): The open response of the attempt
                """
                nonlocal fetched
                declared = response.headers.get('content-length')
                if declared is not None:
                    try:
                        length = int(declared)
                    except ValueError:
                        length = None
                    if length is not None and length > self.max_page_bytes:
                        raise IssueTooLarge(
                            f'Issue page is larger than the limit of {self.max_page_bytes} bytes '
                            f'(content-length {length}): "{response.url}"'
                        )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.max_page_bytes:
                        raise IssueTooLarge(
                            f'Issue page is larger than the limit of {self.max_page_bytes} bytes: '
                            f'"{response.url}"'
                        )
                fetched = (str(response.url), bytes(body))

            async def attempt():
                """
                Send one request attempt of one hop.
                """
                await self.client.stream_once(
                    current, consume, headers=headers, follow_redirects=False)

            try:
                await self.client.retry(current, attempt, self.client.REQUEST_ATTEMPTS)
            except httpx2.HTTPStatusError as e:
                status = e.response.status_code
                if status == 404:
                    raise IssueNotFound(f'Issue page not found (http 404): "{current}"') from None
                if status in REDIRECT_STATUSES:
                    location = e.response.headers.get('location')
                    if not location:
                        raise IssueRedirectError(
                            f'Issue page redirect has no location (http {status}): "{current}"'
                        ) from None
                    if hop >= self.max_redirects:
                        raise IssueRedirectError(
                            f'More than {self.max_redirects} redirects while reading the issue page: '
                            f'"{url}"'
                        ) from None
                    current = self._resolve_location(current, location)
                    continue
                raise IssueError(
                    f'Issue page request failed with http {status}: "{current}"') from None
            except (httpx2.InvalidURL, httpx2.RemoteProtocolError) as e:
                # httpx2 builds the redirect request of a Location header even
                # when redirects are not followed: a malformed location raises here
                raise IssueRedirectError(
                    f'Issue page redirect of "{current}" has an invalid location: {e}') from None
            except httpx2.TransportError as e:
                raise IssueError(f'Issue page request failed: "{current}": {e}') from e
            if fetched is None:
                raise IssueError(f'Issue page request returned no body: "{current}"')
            final_url, body = fetched
            return URL(final_url), body
        raise IssueRedirectError(
            f'More than {self.max_redirects} redirects while reading the issue page: "{url}"')

    async def fetch(self, url):
        """
        Read one Issue or pull request page into a thread.

        The redirects of the page decide the final reference (issue and pull
        request urls redirect to each other, a renamed repository to its new
        path); the final kind selects the parser of the page.

        Args:
            url (str): Url of an Issue or pull request

        Returns:
            IssueThread: The texts and the completeness of the thread

        Raises:
            IssueUrlError: If the url is not an Issue or pull request url
            IssueNotFound: If the page answers 404
            IssueError: If the page layout is not understood, the page is too
                large, a redirect is refused or the request failed
        """
        thread, _ = await self.fetch_with_pages(url)
        return thread

    async def fetch_with_pages(self, url):
        """
        Read one Issue or pull request page into a thread, keeping the raw
        data of every fetched page.

        The redirects of the page decide the final reference (issue and pull
        request urls redirect to each other, a renamed repository to its new
        path); the final kind selects the parser of the page.

        Args:
            url (str): Url of an Issue or pull request

        Returns:
            tuple[IssueThread, list[IssuePage]]: The texts and the completeness
                of the thread, and the raw payload of every fetched page in
                request order

        Raises:
            IssueUrlError: If the url is not an Issue or pull request url
            IssueNotFound: If the page answers 404
            IssueError: If the page layout is not understood, the page is too
                large, a redirect is refused or the request failed
        """
        ref = IssueRef.parse(url)
        final_url, body = await self._get(ref.url)
        try:
            final_ref = IssueRef.parse(str(final_url))
        except IssueUrlError as e:
            raise IssueRedirectError(
                f'Issue page redirected to a URL that is not an issue or pull request: '
                f'"{final_url}"'
            ) from e
        html_text = body.decode('utf-8', errors='replace')
        if final_ref.kind == 'issue':
            thread, pages = self._fetch_issue(html_text, final_ref, str(final_url))
        else:
            thread, pages = await self._fetch_pull(html_text, final_ref, str(final_url))
        if thread.incomplete:
            logger.warning(
                f'Issue thread "{thread.ref.url}" is incomplete '
                f'({thread.reason or "unknown reason"}): some comments may be missing'
            )
        return thread, pages

    def _fetch_issue(self, html_text, ref, url):
        """
        Parse the page of an Issue.

        Args:
            html_text (str): Html of the page
            ref (IssueRef): Reference of the Issue
            url (str): Url of the page after its redirects

        Returns:
            tuple[IssueThread, list[IssuePage]]: The texts and the completeness
                of the thread, and the raw JSON payload of the page
        """
        data = extract_embedded_data(html_text)
        thread = parse_issue_payload(data, ref)
        return thread, [IssuePage(url=url, kind='json', content=data.raw_json)]

    async def _fetch_pull(self, html_text, ref, url):
        """
        Parse the page of a pull request and load its hidden timeline items.

        The comments of every `timeline_more_items` fragment are merged into
        the comments of the page, deduplicated and kept in page order. A
        fragment is requested until no form points to a next one, or until
        `max_timeline_pages` fragments were read; the thread is incomplete in
        the latter case. The raw data of every page is kept: the embedded JSON
        when the page has one, the html of the page or fragment otherwise.

        Args:
            html_text (str): Html of the pull request page
            ref (IssueRef): Reference of the pull request
            url (str): Url of the page after its redirects

        Returns:
            tuple[IssueThread, list[IssuePage]]: The texts and the completeness
                of the thread, and the raw payload of every fetched page in
                request order
        """
        thread, next_url = parse_pull_page(html_text, ref, first_page=True)
        pages = [_page_payload(html_text, url)]
        comments = list(thread.comments)
        seen = {(comment.created_at, comment.database_id, comment.body) for comment in comments}
        incomplete = False
        reason = ''
        page_count = 0
        while next_url:
            if page_count >= self.max_timeline_pages:
                incomplete = True
                reason = 'timeline pages limit'
                break
            page_count += 1
            fragment_url, body = await self._get(next_url)
            fragment_text = body.decode('utf-8', errors='replace')
            pages.append(_page_payload(fragment_text, str(fragment_url)))
            fragment, next_url = parse_pull_page(fragment_text, ref, first_page=False)
            for comment in fragment.comments:
                key = (comment.created_at, comment.database_id, comment.body)
                if key in seen:
                    continue
                seen.add(key)
                comments.append(comment)
        return IssueThread(
            ref=ref,
            title=thread.title,
            body=thread.body,
            comments=comments,
            incomplete=incomplete,
            reason=reason,
        ), pages


class IssueDownloader(CommentDownloader):
    """
    Download the attachments of an Issue or pull request from its url.

    A `CommentDownloader` subclass: the page requests and the attachment
    downloads share the same `AsyncHttpClient` and the same request limiter
    (`attachments.limiter`), and the attachments of one thread are downloaded
    by `CommentDownloader.download(texts)` in its single trio nursery. Only
    the body and the comments of the human authors are handed to the download
    (`IssueThread.attachment_texts`), a bot comment is kept in the thread but
    its attachment links are skipped. `download_issue()` also writes the raw
    data of every fetched page into the working directory.

    Attributes:
        max_page_bytes (int): Limit of one page response in bytes
        fetcher (IssueClient): Reader of the page of the thread
    """

    def __init__(self, work_dir, client=None, token=None, max_bytes=None,
                 concurrency=MAX_CONCURRENT, max_page_bytes=MAX_PAGE_BYTES):
        """
        Args:
            work_dir (str): Absolute path of the working directory the files
                are written to; the folder is created by the atomic write of
                a file when it is missing
            client (AsyncHttpClient, optional): Client the page requests and
                the downloads run on; a client created here is closed by
                aclose(), an injected one belongs to the caller. Defaults to
                None.
            token (str, optional): Token of the run, sent to `github.com` only.
                Defaults to None: anonymous download.
            max_bytes (int, optional): Limit of one attachment size in bytes.
                Defaults to None: no limit.
            concurrency (int): Maximum number of HTTP requests in flight; 1
                makes the attachments download one after another in link
                order. Defaults to MAX_CONCURRENT.
            max_page_bytes (int): Limit of one page response in bytes.
                Defaults to MAX_PAGE_BYTES.

        Raises:
            ValueError: If a limit is not a valid number
        """
        super().__init__(
            work_dir, client=client, token=token, max_bytes=max_bytes, concurrency=concurrency)
        self.max_page_bytes = max_page_bytes
        self.fetcher = IssueClient(
            client=self.attachments.client, token=token, max_page_bytes=max_page_bytes)

    def __repr__(self):
        return f'{self.__class__.__name__}(work_dir="{self.attachments.work_dir}")'

    async def fetch(self, url):
        """
        Read the texts of an Issue or pull request.

        Args:
            url (str): Url of an Issue or pull request

        Returns:
            IssueThread: The texts and the completeness of the thread
        """
        return await self.fetcher.fetch(url)

    async def download_issue(self, url):
        """
        Read the texts of an Issue or pull request, write the raw data of its
        pages and download its attachments.

        Every fetched page is written into the working directory before the
        attachments are downloaded: the embedded `react-app.embeddedData` JSON
        of a page is kept as `{owner}_{repo}_{kind}{number}_{page}.json`, a
        page without it (a `timeline_more_items` fragment of a pull request,
        which holds only data html without scripts or styles) is kept as
        `{owner}_{repo}_{kind}{number}_{page}.html`. Page numbers start at 1
        in request order.

        The attachment links of the body and of the non-bot comments are
        downloaded through the inherited `CommentDownloader.download(texts)`:
        one nursery for every link of the thread, sharing the request limiter
        of this downloader.

        Args:
            url (str): Url of an Issue or pull request

        Returns:
            list[AttachmentFile]: Downloaded files in link order; empty when
                the thread holds no attachment link
        """
        thread, pages = await self.fetcher.fetch_with_pages(url)
        await self._write_pages(thread.ref, pages)
        texts = thread.attachment_texts
        if not texts:
            logger.info(f'No attachment text found in issue thread "{thread.ref.url}"')
            return []
        return await self.download(texts)

    async def _write_pages(self, ref, pages):
        """
        Write the raw data of the fetched pages into the working directory.

        A page file is named by the reference of the thread and the position
        of the page in request order, e.g. `owner1_repo1_issue1_1.json` or
        `owner1_repo1_pull1_2.html`. A file is replaced atomically, a failed
        write leaves neither a half file nor a `.tmp` file behind.

        Args:
            ref (IssueRef): Reference of the thread after its redirects
            pages (list[IssuePage]): Raw payload of every fetched page, in
                request order

        Returns:
            list[str]: Absolute paths of the written files, in request order
        """
        files = []
        for index, page in enumerate(pages, start=1):
            name = f'{ref.owner}_{ref.repo}_{ref.kind}{ref.number}_{index}.{page.kind}'
            file = self.attachments.work_dir.joinpath(name)
            await trio.to_thread.run_sync(atomic_write, str(file), page.content)
            logger.info(f'Saved issue page data "{page.url}" to "{file}"')
            files.append(str(file))
        return files
