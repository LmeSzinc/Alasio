"""
The 123pan WebDAV API layer: one method for each WebDAV operation of the service.

This module wraps the HTTP API of 123pan and nothing above it: it builds the
URLs and headers, sends the requests through AsyncHttpClient with the retry
policy of the service, and parses the answers. Every key it takes is relative to
the base URL of the account ('' is the base collection itself); the binding to a
workspace, the ObjectStore semantics and the composition of several calls into
one store operation live in store.py.

What is specific to 123pan and handled here:

- Basic authentication;
- PROPFIND Depth 0 / 1 / infinity, parsed into DavEntry values of a multistatus
  document; no content digest is carried by any PROPFIND property;
- MKCOL where an existing collection answers 201 and a missing parent 409;
- a single PUT that re-opens the file on every attempt, validates its size and
  returns 201 without checking Content-MD5;
- GET of a file answers 302 to a signed CDN address whose path carries the MD5
  of the stored bytes. digest() reads that MD5 from the response headers without
  following the redirect and without reading one byte of the body;
- DELETE of a file answers 204 (404 for a missing key) and DELETE of a
  collection is recursive;
- requests follow redirects by default (httpx); digest() turns following off to
  read the 302 Location, while get() follows manually to keep the Basic
  credential on the origin and bound the chain.

The retry policy is the shared one of AsyncHttpClient: a transport error and
a status that another attempt may fix (408, 423, 429 and 5xx) are declared in
retry_errors() of WebDavHttpClient (client.py) and retried by the loop of
AsyncHttpClient (REQUEST_ATTEMPTS attempts, RETRY_BACKOFF between them, one
warning per failed attempt), while a refused credential or a missing key is
reported at once. The methods raise Pan123WebDavError carrying the HTTP status
of the refused answer; the store layer turns a 404 into ObjectNotFound and a
missing digest into IncompleteStore.

Rate limits of 123pan are throttles, not errors: the server answers no 429
and sends no Retry-After, it only delays the request. The sustained rates
measured against the real service are independent of concurrency: about 2
requests per second for PUT, about 5 per second for the GET that produces
the 302 digest, for a GET 404, for DELETE and for PROPFIND, while the signed
CDN download is not held to that limit. The limit becomes stricter with
cumulative usage. Each API method below names the rule of its operation.

Because the sustained rate does not grow with parallel requests, every request
to 123pan runs under a trio.CapacityLimiter of its own operation (see
DEFAULT_CONCURRENCY and _base/limiter.py): the limit differs by operation (PUT and
MKCOL about 2 req/s, the GET producing the 302 digest, GET 404, DELETE and
PROPFIND about 5 req/s). The whole 123pan service
is one budget per operation and one channel-wide budget: routing to another host
(the signed CDN address) does not exempt a request, every request holds both its
operation limiter and the global limiter of the channel, and each operation has
a limiter of its own so a slow write path does not block a listing. digest() is
a GET and shares the `get` budget with get(), and every redirect hop of get() is
one request that takes a place of the `get` budget for its own duration.
Callers that fan out tasks wait on this side for a slot instead of piling
requests on the service.
"""

import base64
from typing import List

import httpx2
import msgspec
from yarl import URL

from alasio.deploy_dev.store._base import Limiter, StoreError
from alasio.deploy_dev.store.pan123webdav.client import WebDavHttpClient
from alasio.deploy_dev.store.pan123webdav.utils import (
    DIGEST_HEADERS, MD5_VALUE, decode_href, digest_from_headers, encode_key, normalize_decoded_path, normalize_etag,
    parse_base_url, parse_http_date, parse_location_md5, status_is_200, strip_namespaces, validate_relative
)
from alasio.ext.path.atomic_trio import AtomicFile
from alasio.logger.utils import stringify_event

# the Content-Type of an object whose caller gives none: a pack, an index or a
# manifest is served to a program, never rendered by a browser
DEFAULT_CONTENT_TYPE = 'application/octet-stream'

# the connect budget stays short (a peer that cannot be reached is dropped
# quickly), the read/write budget covers the largest object over a slow uplink
CONNECT_TIMEOUT = 5.0
DEFAULT_TIMEOUT = 120.0

# the default concurrency dictionary of the 123pan channel, keyed by operation
# name plus the required 'default' entry holding the channel-wide limit.
# 123pan throttles by request rate, not by concurrency, and the rate differs by
# operation: PUT and MKCOL sustain about 2 req/s, the GET that produces the 302
# digest, GET 404, DELETE and PROPFIND about 5 req/s. The whole 123pan service
# is one budget per operation: routing a request to another host (the signed CDN
# address) does not exempt it. digest() is a GET and shares the `get` limiter
# with get(); every redirect hop of get() is one request and takes a place of
# the `get` limiter for its own duration. Each operation has its own limiter,
# so a slow write path does not block a listing or a delete, while the
# 'default' entry keeps the total fan-out of one account bounded, and fan-out
# tasks wait on the caller side instead of piling requests on the service.
# The channel limit is 10, above the sum of the per-operation limits a write
# phase holds at once (get 5 + upload 2 + mkcol 2 = 9): the proofs, uploads and
# MKCOLs of a publication do not queue on the channel limiter itself, while the
# per-operation limits stay the real bound of each operation.
DEFAULT_CONCURRENCY = {
    'default': 10,
    'propfind': 5,
    'mkcol': 2,
    'upload': 2,
    'get': 5,
    'delete': 5,
}

# the statuses of a redirect followed by get(), and the limit of a chain
REDIRECT_STATUSES = frozenset((301, 302, 303, 307, 308))
MAX_REDIRECTS = 5

# the properties read from PROPFIND. The response body of a listing stays
# small, and none of these is a content digest: 123pan has no such property,
# getcontentmd5 and checksums fall into the 404 propstat
PROPFIND_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<D:propfind xmlns:D="DAV:"><D:prop>'
    b'<D:resourcetype/>'
    b'<D:getcontentlength/>'
    b'<D:getlastmodified/>'
    b'<D:getetag/>'
    b'<D:getcontenttype/>'
    b'</D:prop></D:propfind>'
)


class Pan123WebDavError(StoreError):
    """
    Raised when the WebDAV server refuses a request or cannot be reached.

    The message names the object and what the server answered, never a
    credential. The attributes are the status of the answer, so a caller that
    needs to tell a credential refusal from a missing key reads it instead of
    parsing a sentence.

    Attributes:
        status (int): Http status of the answer, None when no answer arrived
    """

    def __init__(self, message, status=None):
        """
        Args:
            message (str): Description of the failure, without a credential
            status (int): Http status of the answer. Defaults to None
        """
        super().__init__(message)
        self.status = status


class DigestUnavailable(Pan123WebDavError):
    """
    Raised when a GET answers the object directly without a digest header.

    The server stopped redirecting to the signed CDN address, so the digest
    cannot be read from a Location; without a digest header the store refuses
    the object instead of downloading it to compute a digest.
    """


class DavEntry(msgspec.Struct):
    """
    One DAV:response of a PROPFIND multistatus answer.

    Attributes:
        href (str): Decoded path of the entry, without a trailing slash
        collection (bool): True for a DAV:collection
        size (int): Size of a file, 0 for a collection
        etag (str): Normalized ETag of a file, '' for a collection
        last_modified (float): Unix time of the file, 0.0 for a collection
    """

    href: str
    collection: bool = False
    size: int = 0
    etag: str = ''
    last_modified: float = 0.0


class DavPropfind(msgspec.Struct):
    """
    The parsed answer of one PROPFIND request.

    Attributes:
        entries (List[DavEntry]): The entries of the multistatus document
        server_date (float): Unix time of the Date header of the answer, 0.0
            when the answer carried no usable Date
    """

    entries: List[DavEntry]
    server_date: float = 0.0


class Pan123WebDavApi:
    """
    The WebDAV API of one 123pan account, over AsyncHttpClient.

    An instance is bound to the base URL of the account; every key it takes is
    relative to that base URL and '' is the base collection. The client is
    created on the first request and shared by every task; an injected client
    belongs to the caller and is never closed by aclose().

    Attributes:
        base_url (str): Normalized base URL, no trailing slash
        origin (str): Scheme and authority of the base URL
        timeout (float): Read/write timeout of one request in seconds
        concurrency (dict): Operation name -> requests in flight at once
        default_concurrency (int): Requests in flight at once across every
            operation of the channel
    """

    def __init__(
            self, base_url, username, password, client=None, timeout=DEFAULT_TIMEOUT,
            concurrency=None):
        """
        Args:
            base_url (str): Base URL of the WebDAV collection, e.g.
                'https://webdav.123pan.cn/webdav'
            username (str): Basic auth username, never rendered
            password (str): Basic auth password, never rendered
            client (AsyncHttpClient | httpx2.AsyncClient): Injected client, the
                API sends its requests with it and never closes it. Defaults to
                None: the client is created on the first request
            timeout (float): Read/write timeout of one request in seconds.
                Defaults to DEFAULT_TIMEOUT
            concurrency (dict | int): Overrides of the default concurrency
                dictionary, operation name -> int at least 1 (the operations
                are propfind, mkcol, upload, get and delete; digest shares
                get) and the 'default' channel-wide limit, or an integer limit
                of the whole channel. Defaults to None: DEFAULT_CONCURRENCY

        Raises:
            ValueError: If the base URL, the username, the timeout or the
                concurrency is not usable
        """
        if not username:
            raise ValueError('WebDAV username is empty')
        if ':' in username:
            raise ValueError('WebDAV username must not contain ":"')
        origin, base_path = parse_base_url(base_url)
        self.origin = origin
        self._origin_url = URL(origin).origin()
        self.base_url = origin + base_path
        self._base_path = base_path
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            raise ValueError(f'WebDAV timeout is not a number: "{timeout}"') from None
        if timeout <= 0:
            raise ValueError(f'WebDAV timeout must be positive: {timeout}')
        self.timeout = timeout
        self._limiter = Limiter(DEFAULT_CONCURRENCY, overrides=concurrency)
        self.concurrency = self._limiter.limits
        self.default_concurrency = self._limiter.default_limit
        # the Basic credential is encoded once; the password itself is not kept
        # on the instance, so it cannot leak through a repr or a log of it
        token = base64.b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')
        self._authorization = f'Basic {token}'
        # the shared async client keeps the retry/logging wrapper of the
        # project; an injected client belongs to the caller and is not closed
        self._client = WebDavHttpClient(client)

    @property
    def limiter(self):
        """
        Returns:
            Limiter: The concurrency limiter of this channel
        """
        return self._limiter

    async def aclose(self):
        """
        Close the client of this API when the API created it.
        """
        await self._client.aclose()

    # ------------------------------------------------------------------
    # the WebDAV operations
    # ------------------------------------------------------------------

    async def propfind(self, key, depth=0, collection=False):
        """
        Send PROPFIND for a key and parse the multistatus answer.

        Rate limit: PROPFIND sustains about 5 req/s on 123pan, independent of
        concurrency: requests over the limit are delayed, not refused, so the
        caller bounds it with the same 5 places as the get and delete budget.

        Args:
            key (str): Key relative to the base URL, '' for the base collection
            depth (int): Value of the Depth header, 0 / 1 / infinity. Defaults
                to 0
            collection (bool): Send the trailing slash of a collection path.
                Defaults to False

        Returns:
            DavPropfind: The entries and the Date header of the answer

        Raises:
            Pan123WebDavError: If the answer is not 207 or the multistatus
                document does not parse
        """
        if key:
            validate_relative(key)
        describe = self._describe(key)
        headers = self._headers({
            'Depth': str(depth),
            'Content-Type': 'application/xml; charset=utf-8',
        })
        url = self.url_for_key(key, collection=collection)
        describe_request = f'PROPFIND "{describe}"'

        async def attempt():
            async with self._limiter.get('propfind'):
                return await self._request(
                    'PROPFIND', url, headers=headers, content=PROPFIND_BODY)

        response = await self._retry_request(url, describe_request, attempt)
        if response.status_code != 207:
            raise self._status_error('PROPFIND', describe, response)
        entries = self._parse_multistatus(response.content, describe)
        server_date = parse_http_date(response.headers.get('Date'))
        return DavPropfind(
            entries=entries,
            server_date=server_date if server_date is not None else 0.0,
        )

    async def mkcol(self, key):
        """
        Create a collection with MKCOL.

        123pan answers 201 for a collection that already exists and 405 on
        servers that follow the standard; both mean the collection exists after
        the call, and the status is returned as it arrived. A missing parent
        answers 409.

        Rate limit: MKCOL was not measured on its own. The write path (PUT)
        sustains about 2 req/s independent of concurrency; over the limit the
        server delays the answer (no 429, no Retry-After) instead of refusing
        it.

        Args:
            key (str): Key of the collection relative to the base URL

        Returns:
            int: The success status of the answer (200, 201, 204 or 405)

        Raises:
            Pan123WebDavError: If MKCOL fails; the status of the answer is on
                the error
        """
        if key:
            validate_relative(key)
        describe = self._describe(key)
        url = self.url_for_key(key, collection=True)
        describe_request = f'MKCOL "{describe}"'

        async def attempt():
            async with self._limiter.get('mkcol'):
                return await self._request('MKCOL', url, headers=self._headers())

        response = await self._retry_request(url, describe_request, attempt)
        status = response.status_code
        if status in (200, 201, 204, 405):
            return status
        raise self._status_error('MKCOL', describe, response)

    async def upload(
            self, key, file, size, md5, content_type=None, cache_control=None,
            on_progress=None):
        """
        Upload one object with a single PUT, re-opening the file on every try.

        Each attempt opens the local file again, checks its size against the
        declared one and streams it with a declared Content-Length. Content-MD5
        is sent as well, but 123pan accepts it without checking it: this method
        returns as soon as the server answers a success status and does not
        prove the stored bytes. The proof is digest(), called by the store layer.

        The retry loop is the shared one of AsyncHttpClient: the attempt runs
        under AsyncHttpClient.retry(), so a transport error or a retryable
        status (408, 423, 429, 5xx) repeats the whole attempt with a fresh open
        of the file while attempts are left. A PUT cannot go through
        AsyncHttpClient.request() with its body: a retry of that method reuses
        the body it was given, and an async stream over an open file is drained
        after the first attempt.

        Rate limit: PUT sustains about 2 req/s (2.1 /s alone, 1.6-1.8 /s with
        4-24 parallel PUTs), independent of concurrency; single request latency
        grows with the queue instead (median 2.4 s to 3.9 s under load). Over
        the limit 123pan does not refuse the request: it sends no 429 and no
        Retry-After, it only answers later, so the timeout must cover the wait.
        Every retry spends another PUT from the same budget.

        Args:
            key (str): Key of the object relative to the base URL
            file (str): Path of the local file to send
            size (int): Size of the file in bytes
            md5 (str): Lowercase hex MD5 of the content
            content_type (str): Content-Type of the object, DEFAULT_CONTENT_TYPE
                when None. Defaults to None
            cache_control (str): Cache-Control of the object, unset when None.
                Defaults to None
            on_progress (Callable[[], None]): Called once right before the local
                file of the first attempt is opened, after the upload limiter
                is acquired. Defaults to None

        Returns:
            int: The success status of the PUT (200, 201 or 204)

        Raises:
            Pan123WebDavError: If the write fails, the local file does not have
                the declared size, or the MD5 is not a hex string
        """
        validate_relative(key)
        describe = self._describe(key)
        if size < 0:
            raise Pan123WebDavError(f'Size of "{describe}" is negative: {size}')
        if not isinstance(md5, str) or not MD5_VALUE.match(md5):
            raise Pan123WebDavError(f'MD5 of "{describe}" is not a hex string: "{md5}"')
        content_md5 = base64.b64encode(bytes.fromhex(md5.lower())).decode('ascii')
        headers = self._headers({
            'Content-Length': str(size),
            'Content-MD5': content_md5,
            'Content-Type': content_type or DEFAULT_CONTENT_TYPE,
        })
        if cache_control:
            headers['Cache-Control'] = cache_control

        attempts = self._client.REQUEST_ATTEMPTS
        upload_started = False

        def report_upload():
            nonlocal upload_started
            if upload_started:
                return
            upload_started = True
            if on_progress is not None:
                on_progress()

        async def attempt():
            async with self._limiter.get('upload'):
                report_upload()
                return await self._put_attempt(key, file, size, headers)

        try:
            response = await self._client.retry(self.url_for_key(key), attempt, attempts)
        except httpx2.HTTPStatusError as e:
            raise self._status_error('PUT', describe, e.response) from None
        except httpx2.TransportError as e:
            raise Pan123WebDavError(
                f'PUT of "{describe}" failed after {attempts} attempts: '
                f'{stringify_event(e)}') from None
        if response.status_code in (200, 201, 204):
            return response.status_code
        raise self._status_error('PUT', describe, response)

    async def digest(self, key, on_progress=None):
        """
        Read the server MD5 of a stored object without downloading it.

        The GET does not follow the redirect and does not read the response
        body: the stream is closed as soon as the headers arrive. A 302 or
        another redirect carries the MD5 in a path segment of its Location. A
        directly answered 200 or 206 is accepted only when a digest header
        names the MD5; without one DigestUnavailable is raised instead of
        downloading the object to prove it.

        The request runs under the shared retry loop of AsyncHttpClient:
        each attempt takes the get limiter around a single-shot stream_once(),
        and AsyncHttpClient.retry() repeats the attempt outside the limiter.
        A transport error or a retryable status is tried again, a 404 is raised
        at once.

        Rate limit: the GET that produces the 302 sustains about 5 req/s
        (5.1-5.4 /s from 1 to 24 concurrent requests), one request per 200 ms,
        and a GET 404 is held to the same 5 req/s. Over the limit the answer
        is delayed, not refused: no 429 and no Retry-After are sent. Every
        retry spends another GET from the same budget. digest() is a GET and
        takes a place of the `get` limiter, shared with get().

        Args:
            key (str): Key of the object relative to the base URL
            on_progress (Callable[[], None]): Called once right before the first
                GET request is sent, after the get limiter is acquired.
                Defaults to None

        Returns:
            str: Lowercase hex MD5 reported by the server

        Raises:
            DigestUnavailable: If the server answers directly without a digest
                header
            Pan123WebDavError: If the request fails or the answer carries no
                usable digest in an unexpected shape
        """
        validate_relative(key)
        describe = self._describe(key)
        headers = self._headers({'Range': 'bytes=0-0'})
        captured = {}

        async def consume(response):
            """
            Capture the headers of the streamed answer and never read its body.

            Args:
                response (httpx2.Response): The open streamed response
            """
            captured['status'] = response.status_code
            captured['location'] = response.headers.get('location', '')
            captured['digest_headers'] = {
                name: response.headers.get(name)
                for name in DIGEST_HEADERS
                if response.headers.get(name)
            }

        attempts = self._client.REQUEST_ATTEMPTS
        url = self.url_for_key(key)
        started = False

        def report_request():
            nonlocal started
            if started:
                return
            started = True
            if on_progress is not None:
                on_progress()

        async def attempt():
            async with self._limiter.get('get'):
                report_request()
                await self._client.stream_once(
                    url, consume, headers=headers,
                    timeout=self._request_timeout(), follow_redirects=False)

        try:
            # AsyncHttpClient.stream_once(): the wrapper opens the stream through
            # the raw client with its timeout, and the consumer returns before
            # reading one byte of the body; a retryable failure repeats the
            # whole streamed attempt under the shared retry loop
            await self._client.retry(url, attempt, attempts)
        except httpx2.HTTPStatusError as e:
            raise self._status_error('GET', describe, e.response) from None
        except httpx2.TransportError as e:
            raise Pan123WebDavError(
                f'GET of "{describe}" failed after {attempts} attempts: '
                f'{stringify_event(e)}') from None
        status = captured.get('status')
        location = captured.get('location', '')
        digest_headers = captured.get('digest_headers') or {}
        if status in REDIRECT_STATUSES:
            digest = parse_location_md5(location)
            if not digest:
                raise Pan123WebDavError(
                    f'GET of "{describe}" answered {status} without a content MD5 in its '
                    f'Location header', status=status)
            return digest
        if status in (200, 206):
            digest = digest_from_headers(digest_headers)
            if digest:
                return digest
            raise DigestUnavailable(
                f'GET of "{describe}" answered {status} instead of a redirect and carries '
                f'no content digest header, so the server no longer reports a digest '
                f'without downloading the object', status=status)
        raise Pan123WebDavError(
            f'GET of "{describe}" answered an unexpected status {status}',
            status=status)

    async def get(self, key):
        """
        Read one object, following the redirect to the signed CDN address.

        The WebDAV origin answers 302 with a Location; the content is fetched
        from that location without sending the WebDAV credential to another
        host. An empty object is a 200 with zero bytes, which is returned as
        b'' rather than raised.

        Rate limit: the origin GET that produces the 302 is held to the GET
        limit of about 5 req/s (shared with digest()); the CDN download itself
        was measured at 469 req/s, 8.4 MiB/s, but the whole 123pan service is
        one budget and routing to another host does not exempt a request, so
        each redirect hop (the origin GET and the CDN GET) takes a place of
        the `get` limiter for the duration of that request. Over the server
        limit the answer is delayed, not refused: no 429 and no Retry-After
        are sent.

        Args:
            key (str): Key of the object relative to the base URL

        Returns:
            bytes: Content of the object

        Raises:
            Pan123WebDavError: If the read fails; the status of the answer is on
                the error (404 for a missing key)
        """
        validate_relative(key)
        describe = self._describe(key)
        response = await self._get_with_redirects(self.url_for_key(key), describe)
        if 200 <= response.status_code < 300:
            return response.content
        raise self._status_error('GET', describe, response)

    async def delete(self, key, collection=False, on_progress=None):
        """
        Delete one object or collection.

        123pan deletes a collection recursively; a missing key answers 404. The
        status of a successful delete is returned as it arrived (200 or 204);
        every other status raises, including the 404 of a missing key, so the
        store layer decides whether a missing key is a success.

        Rate limit: DELETE sustains about 5 req/s (997 deletes took 199 s),
        independent of concurrency; over the limit the answer is delayed, not
        refused (no 429, no Retry-After). Every retry spends another DELETE
        from the same budget.

        Args:
            key (str): Key relative to the base URL
            collection (bool): Send the trailing slash of a collection path.
                Defaults to False
            on_progress (Callable[[], None]): Called once right before the first
                DELETE request is sent, after the delete limiter is acquired.
                Defaults to None

        Returns:
            int: The success status of the DELETE (200 or 204)

        Raises:
            Pan123WebDavError: If the delete fails; the status is on the error
        """
        validate_relative(key)
        describe = self._describe(key)
        url = self.url_for_key(key, collection=collection)
        describe_request = f'DELETE "{describe}"'
        started = False

        def report_delete():
            nonlocal started
            if started:
                return
            started = True
            if on_progress is not None:
                on_progress()

        async def attempt():
            async with self._limiter.get('delete'):
                report_delete()
                return await self._request('DELETE', url, headers=self._headers())

        response = await self._retry_request(url, describe_request, attempt)
        if response.status_code in (200, 204):
            return response.status_code
        raise self._status_error('DELETE', describe, response)

    # ------------------------------------------------------------------
    # URLs and headers
    # ------------------------------------------------------------------

    def _describe(self, key):
        """
        Name a key of the API in a message.

        Args:
            key (str): Key relative to the base URL, '' for the base collection

        Returns:
            str: The key, or the base URL for the base collection
        """
        return key if key else self.base_url

    def _path_for_key(self, key, collection=False):
        """
        The path of a request for a key.

        Args:
            key (str): Key without a leading slash
            collection (bool): Add the trailing slash of a collection. Defaults
                to False

        Returns:
            str: Path of the URL, e.g. '/webdav/Author_Repo/v1/data.bin'
        """
        encoded = encode_key(key)
        path = self._base_path
        if encoded:
            path = f'{path}/{encoded}' if path else '/' + encoded
        if collection and not path.endswith('/'):
            path += '/'
        if not path:
            path = '/'
        return path

    def url_for_key(self, key, collection=False):
        """
        Build the absolute URL of a key.

        Args:
            key (str): Key without a leading slash
            collection (bool): Add the trailing slash of a collection. Defaults
                to False

        Returns:
            str: Absolute URL
        """
        return self.origin + self._path_for_key(key, collection=collection)

    def decoded_path(self, key, collection=False):
        """
        The decoded path of a key, for matching PROPFIND hrefs.

        Args:
            key (str): Key without a leading slash
            collection (bool): Add the trailing slash of a collection. Defaults
                to False

        Returns:
            str: Decoded path, e.g. '/webdav/Author_Repo/v1/'
        """
        return URL(self._path_for_key(key, collection=collection)).path

    def _headers(self, extra=None, auth=True):
        """
        Build the headers of a request.

        Args:
            extra (dict): Additional headers. Defaults to None
            auth (bool): Add the Basic Authorization header. Defaults to True

        Returns:
            dict: Request headers
        """
        headers = dict(extra or {})
        if auth:
            headers['Authorization'] = self._authorization
        return headers

    def _request_timeout(self):
        """
        The httpx timeout of one request.

        Returns:
            httpx2.Timeout: Short connect/pool budget and the API timeout for
                read and write
        """
        return httpx2.Timeout(
            connect=CONNECT_TIMEOUT,
            read=self.timeout,
            write=self.timeout,
            pool=CONNECT_TIMEOUT,
        )

    # ------------------------------------------------------------------
    # HTTP plumbing
    # ------------------------------------------------------------------

    async def _request(self, method, url, headers=None, **kwargs):
        """
        Send one request attempt through AsyncHttpClient and return the response.

        The retry loop and the concurrency limiters belong to the API method
        that owns the operation: each attempt enters limiter.get(operation)
        around this call, and AsyncHttpClient.retry() repeats the attempt with
        the backoff outside the limiter. A status error is raised as the HTTP
        status error and turned into the response by _retry_request(); an
        exhausted transport error is mapped to Pan123WebDavError there. A
        caller that needs the redirect answer itself (digest) calls the client
        directly with follow_redirects=False.

        Args:
            method (str): Http method
            url (str): URL of the request
            headers (dict): Request headers. Defaults to None
            **kwargs: Any other argument of AsyncHttpClient.request_once()

        Returns:
            httpx2.Response: The response of the attempt

        Raises:
            httpx2.HTTPError: If the request fails or the server refuses it
        """
        timeout = kwargs.pop('timeout', None) or self._request_timeout()
        kwargs.setdefault('follow_redirects', True)
        return await self._client.request_once(
            method, url, headers=headers, timeout=timeout, **kwargs)

    async def _retry_request(self, url, describe, attempt):
        """
        Run one request attempt under the shared retry loop and map failures.

        The attempt is called once per try and owns the limiter; the wait
        between tries happens outside the limiter. A status error is returned
        as its response so the caller raises the error of the operation, and
        an exhausted transport error becomes a Pan123WebDavError.

        Args:
            url (str): URL of the request, for the log
            describe (str): Description of the request for messages
            attempt (Callable[[], Awaitable[httpx2.Response]]): One attempt

        Returns:
            httpx2.Response: The response of the last attempt

        Raises:
            Pan123WebDavError: If every attempt failed with a transport error
        """
        attempts = self._client.REQUEST_ATTEMPTS
        try:
            return await self._client.retry(url, attempt, attempts)
        except httpx2.HTTPStatusError as e:
            return e.response
        except httpx2.TransportError as e:
            raise Pan123WebDavError(
                f'{describe} failed after {attempts} attempts: {stringify_event(e)}'
            ) from None

    async def _put_attempt(self, key, file, size, headers):
        """
        Run one PUT attempt with a fresh open of the local file.

        The request is single-shot (attempts=1): upload() runs this method under
        the shared retry loop of AsyncHttpClient, which calls it again with a
        fresh open on the next attempt. The status of the answer is classified
        by the client: a retryable status raises RetryableStatusError and
        another non-2xx status raises HTTPStatusError.

        Args:
            key (str): Key of the object relative to the base URL
            file (str): Path of the local file
            size (int): Declared size in bytes
            headers (dict): Request headers of the PUT

        Returns:
            httpx2.Response: The answer of the server

        Raises:
            httpx2.HTTPError: If the request fails or the server refuses it
            Pan123WebDavError: If the open file does not have the declared size
        """
        describe = self._describe(key)
        url = self.url_for_key(key)
        async with await AtomicFile.open(file, 'rb') as f:
            actual = (await f.stat()).st_size
            if actual != size:
                raise Pan123WebDavError(
                    f'Size of "{describe}" is declared {size} bytes, the file has {actual}')
            # AsyncHttpClient.request() with attempts=1: the shared status
            # handling raises a retryable status as RetryableStatusError, and
            # the outer retry() of upload() opens the file again for the next
            # attempt; the caller holds the upload limiter
            return await self._client.request(
                'PUT', url, headers=headers,
                content=f.read_chunks(), timeout=self._request_timeout(), attempts=1,
                follow_redirects=True)

    async def _get_with_redirects(self, url, describe):
        """
        GET a URL, following redirects without sending the credential away.

        Args:
            url (str): URL of the object on the WebDAV origin
            describe (str): Key of the object, for messages

        Returns:
            httpx2.Response: Final response with its body read

        Raises:
            Pan123WebDavError: If a redirect has no Location or exceeds the
                limit, or a request fails
        """
        current = url
        auth = True
        redirects = 0
        origin = self._origin_url
        while True:
            request_url = current
            use_auth = auth
            describe_request = f'GET "{describe}"'

            async def attempt(url=request_url, with_auth=use_auth):
                async with self._limiter.get('get'):
                    return await self._request(
                        'GET', url, headers=self._headers(auth=with_auth), follow_redirects=False)

            response = await self._retry_request(request_url, describe_request, attempt)
            if response.status_code not in REDIRECT_STATUSES:
                return response
            location = response.headers.get('location')
            if not location:
                raise Pan123WebDavError(
                    f'GET of "{describe}" answered {response.status_code} without a Location '
                    f'header', status=response.status_code)
            redirects += 1
            if redirects > MAX_REDIRECTS:
                raise Pan123WebDavError(
                    f'GET of "{describe}" exceeded {MAX_REDIRECTS} redirects')
            current_url = URL(current).join(URL(location))
            if current_url.origin() != origin:
                # the signed CDN URL is self-contained; the Basic credential
                # belongs to the origin and is never sent to another host
                auth = False
            current = str(current_url)

    def _status_error(self, method, describe, response):
        """
        Build the store error of a refused answer.

        Args:
            method (str): Http method of the request
            describe (str): Key or collection the request was about
            response (httpx2.Response): The refused answer

        Returns:
            Pan123WebDavError: The error carrying the status of the answer
        """
        status = response.status_code
        detail = str(status)
        reason = getattr(response, 'reason_phrase', '') or ''
        if reason:
            detail += f' {reason}'
        if status in (401, 403):
            detail += (
                ' (check the username and password of the WebDAV remote and its '
                'permission on the collection)')
        return Pan123WebDavError(f'{method} of "{describe}" failed: {detail}', status=status)

    # ------------------------------------------------------------------
    # multistatus parsing
    # ------------------------------------------------------------------

    def _parse_multistatus(self, content, describe):
        """
        Parse a 207 Multi-Status answer into DavEntry values.

        Only the properties of the 200 propstat are read; the 404 propstat of a
        property a collection does not have (a collection has no size or ETag)
        is ignored. A file entry without a usable size or modification time is
        a broken answer of the server, not a value to guess.

        Args:
            content (bytes): Body of the 207 answer
            describe (str): Key or collection of the request, for messages

        Returns:
            list[DavEntry]: The entries of the multistatus document

        Raises:
            Pan123WebDavError: If the xml does not parse or a file entry is
                missing its size or modification time
        """
        import xml.etree.ElementTree as ElementTree

        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as e:
            raise Pan123WebDavError(
                f'PROPFIND of "{describe}" returned malformed xml: {e}') from None
        strip_namespaces(root)
        entries = []
        for response in root.findall('response'):
            href = response.findtext('href')
            if not href:
                continue
            props = {}
            collection = False
            for propstat in response.findall('propstat'):
                if not status_is_200(propstat.findtext('status')):
                    continue
                prop = propstat.find('prop')
                if prop is None:
                    continue
                for child in prop:
                    tag = child.tag
                    if not isinstance(tag, str):
                        continue
                    if tag == 'resourcetype':
                        if child.find('collection') is not None:
                            collection = True
                    else:
                        props[tag] = (child.text or '').strip()
            path = normalize_decoded_path(decode_href(href))
            if collection:
                entries.append(DavEntry(href=path, collection=True))
                continue
            size_text = props.get('getcontentlength')
            try:
                size = int(size_text)
            except (TypeError, ValueError):
                raise Pan123WebDavError(
                    f'PROPFIND of "{describe}" reports no usable size for "{path}"') from None
            if size < 0:
                raise Pan123WebDavError(
                    f'PROPFIND of "{describe}" reports a negative size for "{path}": {size}')
            last_modified = parse_http_date(props.get('getlastmodified'))
            if last_modified is None:
                raise Pan123WebDavError(
                    f'PROPFIND of "{describe}" reports an unusable modification time for '
                    f'"{path}": "{props.get("getlastmodified", "")}"')
            entries.append(DavEntry(
                href=path,
                collection=False,
                size=size,
                etag=normalize_etag(props.get('getetag')),
                last_modified=last_modified,
            ))
        return entries
