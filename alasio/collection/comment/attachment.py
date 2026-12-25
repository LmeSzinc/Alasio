"""
Download one attachment of an Issue or a pull request into a local file.

The attachments of GitHub live behind the upload URLs of a thread: a download
is a redirect chain that ends on a signed storage URL, and the archives and
images are large, so the body is streamed into a file of the working
directory the caller names instead of being read into memory. The file of an
attachment is named by the sha1 of its URL (`{work_dir}/{sha1(url)}`) and is
written with `atomic_write_stream_async()`, so the folder is created when it
is missing, a finished file replaces the old one atomically and a failed
transfer leaves neither a half file nor a `.tmp` file behind.

`AttachmentDownloader` runs the download over the `AsyncHttpClient` of the
deploy domain and applies the policy of the collection CI:

- Only the upload URLs of GitHub are accepted as the initial URL.
- Redirects are followed by hand (at most MAX_REDIRECTS hops): every hop must
  be http(s) without credentials and without a local or private host, and the
  token only goes to `github.com`. A redirect to a pre-signed storage URL
  therefore carries no `Authorization` header (storage answers
  `403 HeadersNotSigned` when a proxy adds one).
- Transport errors (including timeouts) are retried by the http client, which
  restarts the whole transfer of a hop; a status error is the answer of the
  server and raises at once.
- `max_bytes` limits the size of one file, checked against Content-Length and
  while streaming.

A private repository reads the attachments of its threads with the
`GITHUB_TOKEN` of the run (the token of the repository can read its own
issues and pull requests); a public repository downloads without a token.
"""
import ipaddress
from hashlib import sha1

import httpx2
import msgspec
import trio
from yarl import URL

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.ext.path import PathStr
from alasio.ext.path.atomic_trio import atomic_write_stream_async
from alasio.logger import logger

# Host and path of the drag-and-drop upload URLs of GitHub
GITHUB_HOST = 'github.com'
GITHUB_UPLOAD_PREFIX = '/user-attachments/assets/'
# Host of the older image upload URLs of GitHub
USER_IMAGES_HOST = 'user-images.githubusercontent.com'

# Redirect statuses followed by hand, see _download_file()
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Redirects of one download: the initial URL and every redirect target
# Redirects of one download: the initial URL and every redirect target
MAX_REDIRECTS = 5
# HTTP requests of one downloader in flight at the same time; the retry wait
# of the http client happens outside the limiter
MAX_CONCURRENT = 4


class AttachmentError(Exception):
    """
    Raised when an attachment cannot be downloaded: an invalid URL, a
    redirect the policy refuses or a failed request.
    """


class AttachmentNotFound(AttachmentError):
    """
    Raised when the attachment no longer exists (http 404).
    """


class AttachmentTooLarge(AttachmentError):
    """
    Raised when the attachment is larger than the byte limit of the download.
    """


class AttachmentFile(msgspec.Struct):
    """
    One attachment downloaded into a local file.

    Attributes:
        url (str): Attachment URL the file was downloaded from
        file (str): Absolute path of the downloaded file, named by the sha1
            of the URL
        sha1 (str): Lowercase hex SHA-1 of the file content
        size (int): Size of the file in bytes
    """
    url: str
    file: str
    sha1: str
    size: int


def _validate_attachment_url(url):
    """
    Validate the initial URL of an attachment link.

    Only the upload URLs GitHub generates when a file is dragged into an
    Issue or a pull request are accepted: `https://github.com/user-attachments/assets/<uuid>`
    and the older `https://user-images.githubusercontent.com/...`. The URL is
    parsed by yarl and must use https, carry no credentials and no explicit
    port; an invalid URL or port is refused.

    Args:
        url (str): Attachment URL of a body or a comment

    Returns:
        str: The URL as given

    Raises:
        AttachmentError: If the URL is not an allowed upload URL
    """
    if not isinstance(url, str):
        raise AttachmentError(f'Attachment URL must be a string, got {type(url).__name__}')
    try:
        parsed = URL(url)
    except ValueError as e:
        raise AttachmentError(f'Attachment URL is invalid: "{url}": {e}') from None
    if parsed.scheme != 'https':
        raise AttachmentError(f'Attachment URL must use https: "{url}"')
    if parsed.raw_user is not None or parsed.raw_password is not None or '@' in parsed.raw_authority:
        raise AttachmentError(f'Attachment URL must not carry credentials: "{url}"')
    if parsed.explicit_port is not None:
        raise AttachmentError(f'Attachment URL must not name a port: "{url}"')
    host = parsed.host or ''
    if host == GITHUB_HOST:
        uploaded = parsed.raw_path[len(GITHUB_UPLOAD_PREFIX):]
        if not parsed.raw_path.startswith(GITHUB_UPLOAD_PREFIX) or not uploaded or '/' in uploaded:
            raise AttachmentError(f'Attachment URL is not a user-attachments upload URL: "{url}"')
        return url
    if host == USER_IMAGES_HOST:
        if parsed.raw_path in ('', '/'):
            raise AttachmentError(f'Attachment URL has no upload path: "{url}"')
        return url
    raise AttachmentError(f'Attachment URL host is not allowed: "{url}"')


def _is_blocked_host(host):
    """
    Check whether a host names the local machine or a non-public address.

    Args:
        host (str): Host name or ip literal of a URL

    Returns:
        bool: True for `localhost`, a loopback, private, link-local, reserved,
            multicast or unspecified ip address, or an empty host
    """
    host = host.strip('[]').lower()
    if not host:
        return True
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _validate_redirect_url(current, location):
    """
    Resolve and validate one redirect target of an attachment download.

    The location is resolved against the URL of the hop by yarl; an invalid
    location and a malformed port are refused.

    Args:
        current (str): URL of the request that answered the redirect
        location (str): Location header of the response

    Returns:
        str: Absolute URL of the redirect target

    Raises:
        AttachmentError: If the location is invalid, the target is not
            http(s), carries credentials, or names a local or private host
    """
    try:
        url = URL(current).join(URL(location))
    except ValueError as e:
        raise AttachmentError(f'Attachment redirect has an invalid location: "{location}": {e}') from None
    if url.scheme not in ('http', 'https'):
        raise AttachmentError(f'Attachment redirect must stay on http(s): "{location}"')
    if url.raw_user is not None or url.raw_password is not None or '@' in url.raw_authority:
        raise AttachmentError(f'Attachment redirect must not carry credentials: "{url}"')
    if _is_blocked_host(url.host or ''):
        raise AttachmentError(f'Attachment redirect to a local or private host is refused: "{url}"')
    return str(url)


def _headers_for(url, token):
    """
    Build the headers of one hop.

    The token is sent to `github.com` only: a redirect to a storage host (S3
    pre-signed URLs) must not carry the `Authorization` header, the storage
    answers it with `403 HeadersNotSigned`.

    Args:
        url (str): URL of the hop
        token (str | None): Token of the run, None for an anonymous download

    Returns:
        dict[str, str]: Headers of the request
    """
    if token and URL(url).host == GITHUB_HOST:
        return {'Authorization': f'Bearer {token}'}
    return {}


class AttachmentDownloader:
    """
    Download attachments into files of a working directory.

    One instance holds the `AsyncHttpClient` of the downloads, the request
    limiter and the policy of the collection CI: the token of the run and the
    byte limit. Every file lands in `work_dir`, named by the sha1 of the URL
    it was downloaded from; the folder is created by the atomic write of the
    file when it is missing. Up to `concurrency` (default MAX_CONCURRENT) http
    requests are in flight at once; the wait before a retry is taken outside
    the limiter, so a backing-off transfer does not hold a place another
    request could use.

    Attributes:
        work_dir (PathStr): Absolute path of the working directory the files
            are written to
        client (AsyncHttpClient): Client the downloads run on
        concurrency (int): Maximum number of HTTP requests in flight
        limiter (trio.CapacityLimiter): Limiter of the HTTP requests in
            flight, `concurrency` places
        token (str | None): Token sent to `github.com` only, None for an
            anonymous download
        max_bytes (int | None): Limit of one file size in bytes, None for no
            limit
    """

    def __init__(self, work_dir, client=None, token=None, max_bytes=None, concurrency=MAX_CONCURRENT):
        """
        Args:
            work_dir (str): Absolute path of the working directory the files
                are written to; the folder is created by the atomic write of
                a file when it is missing
            client (AsyncHttpClient, optional): Client the downloads run on; a
                client created here is closed by aclose(), an injected one
                belongs to the caller. Defaults to None.
            token (str, optional): Token of the run, sent to `github.com` only.
                Defaults to None: anonymous download.
            max_bytes (int, optional): Limit of one file size in bytes.
                Defaults to None: no limit.
            concurrency (int): Maximum number of HTTP requests in flight.
                Defaults to MAX_CONCURRENT.

        Raises:
            ValueError: If concurrency is not a positive integer
        """
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
            raise ValueError(f'Concurrency must be a positive integer, got {concurrency!r}')
        self.work_dir = PathStr.new(work_dir).abspath()
        self.client = client if client is not None else AsyncHttpClient()
        self._own_client = client is None
        self.concurrency = concurrency
        self.limiter = trio.CapacityLimiter(concurrency)
        self.token = token
        self.max_bytes = max_bytes

    def __repr__(self):
        return f'{self.__class__.__name__}(work_dir="{self.work_dir}")'

    async def __aenter__(self):
        """
        Returns:
            AttachmentDownloader: This downloader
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

        An injected client belongs to the caller and is left alone. Closing
        is idempotent.
        """
        if self._own_client:
            await self.client.aclose()

    def _file_for_url(self, url):
        """
        The local file of an attachment URL.

        The file is named by the sha1 of the URL, so the same attachment
        always lands on the same file of the working directory while two
        attachments never share a name.

        Args:
            url (str): Attachment URL

        Returns:
            PathStr: Absolute path of the file, its folder created on write
        """
        return self.work_dir.joinpath(sha1(url.encode('utf-8')).hexdigest())

    async def _download_file(self, url):
        """
        Download the file of one attachment URL, following its redirects.

        The redirect chain is followed by hand (at most MAX_REDIRECTS hops):
        every hop is resolved and validated by `yarl`, and the token only
        goes to `github.com`. One hop runs through `AsyncHttpClient.retry()`
        around a single shot `AsyncHttpClient.stream_once()`: only the
        request itself takes a place of the request limiter, the wait before
        a retry happens outside the limiter, so a backing-off transfer does
        not occupy the budget of another request. A transport error,
        including one in the middle of the body, retries the request and the
        consumer runs again; the atomic write of a failed attempt leaves
        neither a partial file nor a `.tmp` file behind. The body is counted
        and hashed chunk by chunk, so a file larger than `max_bytes` is
        refused while it streams.

        Args:
            url (str): Attachment URL of an Issue or a pull request

        Returns:
            AttachmentFile: The downloaded file

        Raises:
            AttachmentNotFound: If the server answers 404
            AttachmentTooLarge: If the body is larger than max_bytes
            AttachmentError: If a redirect or the status cannot be used, or
                the transfer failed on every attempt of the client
        """
        file = self._file_for_url(url)
        current = url
        for hop in range(MAX_REDIRECTS + 1):
            headers = _headers_for(current, self.token)
            downloaded = None

            async def consume(response):
                """
                Stream the body of a 200 response into the file of the URL.

                Every attempt measures its own bytes: a transfer retried by
                the http client restarts from scratch, the partial file of
                the failed attempt is removed by the atomic write.

                Args:
                    response (httpx2.Response): The open response of the attempt
                """
                nonlocal downloaded
                declared = response.headers.get('content-length')
                if self.max_bytes is not None and declared is not None:
                    try:
                        length = int(declared)
                    except ValueError:
                        length = None
                    if length is not None and length > self.max_bytes:
                        raise AttachmentTooLarge(
                            f'Attachment is larger than the limit of {self.max_bytes} bytes '
                            f'(content-length {length}): "{response.url}"'
                        )
                hasher = sha1()
                size = 0

                async def chunks():
                    """
                    Yields:
                        bytes: Chunks of the response body as they arrive
                    """
                    nonlocal size
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if self.max_bytes is not None and size > self.max_bytes:
                            raise AttachmentTooLarge(
                                f'Attachment is larger than the limit of {self.max_bytes} bytes: "{response.url}"'
                            )
                        hasher.update(chunk)
                        yield chunk

                await atomic_write_stream_async(file, chunks())
                downloaded = hasher.hexdigest(), size

            attempts = self.client.REQUEST_ATTEMPTS

            async def attempt():
                """
                Send one request attempt within the request limiter.

                Only the request holds a limiter place; the wait before a
                retry is taken by the http client outside it.
                """
                async with self.limiter:
                    await self.client.stream_once(
                        current, consume, headers=headers, follow_redirects=False
                    )

            try:
                await self.client.retry(current, attempt, attempts)
            except httpx2.HTTPStatusError as e:
                status = e.response.status_code
                if status == 404:
                    raise AttachmentNotFound(f'Attachment not found (http 404): "{current}"') from None
                if status in REDIRECT_STATUSES:
                    location = e.response.headers.get('location')
                    if not location:
                        raise AttachmentError(
                            f'Attachment redirect has no location (http {status}): "{current}"'
                        ) from None
                    if hop >= MAX_REDIRECTS:
                        raise AttachmentError(
                            f'More than {MAX_REDIRECTS} redirects while downloading the attachment: "{url}"'
                        ) from None
                    current = _validate_redirect_url(current, location)
                    continue
                raise AttachmentError(f'Attachment request failed with http {status}: "{current}"') from None
            except (httpx2.InvalidURL, httpx2.RemoteProtocolError) as e:
                # httpx2 builds the redirect request of a Location header even
                # when redirects are not followed: a malformed location raises here
                raise AttachmentError(f'Attachment redirect of "{current}" has an invalid location: {e}') from None
            except httpx2.TransportError as e:
                raise AttachmentError(f'Attachment download failed: "{current}": {e}') from e
            if downloaded is None:
                raise AttachmentError(f'Attachment download returned no body: "{current}"')
            digest, size = downloaded
            return AttachmentFile(url=url, file=str(file), sha1=digest, size=size)

    async def download(self, url):
        """
        Download one attachment URL into the file of the working directory.

        The redirect chain is followed by hand, see `_download_file()`. The
        token is sent to `github.com` only, so a public repository downloads
        without a token while a private repository passes the `GITHUB_TOKEN`
        of the run; the logs and the errors never contain the token.

        Args:
            url (str): Attachment URL of an Issue or a pull request

        Returns:
            AttachmentFile: The downloaded file

        Raises:
            AttachmentError: If the URL, a redirect or a status is refused, or
                the transfer failed on every attempt of the client
            AttachmentNotFound: If the attachment does not exist (http 404)
            AttachmentTooLarge: If the content is larger than max_bytes
        """
        _validate_attachment_url(url)
        file = await self._download_file(url)
        logger.info(f'Downloaded attachment "{url}" ({file.size} bytes) to "{file.file}"')
        return file
