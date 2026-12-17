"""
The COS API layer: one method for each object operation of the bucket API.

This module wraps the HTTP API of COS and nothing above it: it builds the URLs
and the signed headers, sends the requests through AsyncHttpClient with the
shared retry policy of httpclient, and parses the answers. Every key it takes
is relative to the bucket root, '' naming the bucket itself; the binding to a
workspace prefix, the ObjectStore semantics and the mapping of a missing key or
bucket live in store.py.

What is specific to COS and handled here:

- the q-sign-algorithm=sha1 Authorization header of sign.py, signed per request
  over the decoded key while the URL carries the escaped path;
- ListObjectsV2 with a continuation token, parsed into CosEntry values;
- a single PUT carrying Content-MD5 and Content-Length, re-opening the local
  file on every attempt because a body is consumed once;
- HEAD Object for the size, ETag, Last-Modified and x-cos-hash-crc64ecma of one
  object;
- GET Object and DELETE Object;
- XML error documents parsed into CosError carrying the status and the code of
  the server answer.

Every request of the API shares one channel-wide concurrency limiter (see
DEFAULT_CONCURRENCY and _base/limiter.py): the service has one budget for all
operations, so a request waits on the caller side for a place instead of
piling requests on the service. The limit of a retry is held by the attempt
that sends it, and a request that needs the status of another object (the
HEAD a PUT without an ETag costs) takes a new place of its own.

The retry policy is the shared one of AsyncHttpClient: an attempt that fails
with a transport error is repeated REQUEST_ATTEMPTS times with a
RETRY_BACKOFF wait between attempts and a warning log per failed attempt. A
status answer (4xx / 5xx) is the answer of the server and is never retried.
The API methods own the retry loop and the limiter of each request: every
request attempt enters the channel limiter around a single-shot
AsyncHttpClient.request_once() call, while the wait between attempts happens
outside the limiter. PUT goes through AsyncHttpClient.retry()
around _put_attempt(), which opens the file and signs the request again on
every attempt because the body of an upload cannot be reused.
"""

import base64
import time
from typing import List

import httpx2
import msgspec
from yarl import URL

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy_dev.store._base import Limiter, ObjectInfo, StoreError
from alasio.deploy_dev.store.cos.sign import CosSigner
from alasio.deploy_dev.store.cos.utils import (
    CONNECT_TIMEOUT, CRC64_HEADER, DEFAULT_CONTENT_TYPE, DEFAULT_TIMEOUT, MAX_PUT_SIZE, PAGE_SIZE, encode_key,
    md5_from_etag, normalize_etag, parse_endpoint, parse_http_date, parse_iso8601, strip_namespaces, validate_relative
)
from alasio.ext.path.atomic_trio import AtomicFile
from alasio.logger.utils import stringify_event

# the default concurrency dictionary of the COS channel: COS has one budget
# for every operation, so list, head, get, put and delete share the single
# 'default' limit and a slow operation leaves its places to no one else
DEFAULT_CONCURRENCY = {
    'default': 8,
}


class CosError(StoreError):
    """
    Raised when COS refuses a request or cannot be reached.

    The attributes are the status and the error code of the server answer, not
    parsed out of a message: a caller that needs to tell a missing bucket from a
    denied key reads them, and the message stays a sentence for a log.

    Attributes:
        status (int): Http status of the answer, None when no answer arrived
        code (str): Code of the XML error body, e.g. 'SignatureDoesNotMatch',
            None when the answer carried no error document
    """

    def __init__(self, message, status=None, code=None):
        """
        Args:
            message (str): Description of the failure, without a credential
            status (int): Http status of the answer. Defaults to None
            code (str): Error code of the answer. Defaults to None
        """
        super().__init__(message)
        self.status = status
        self.code = code


class CosEntry(msgspec.Struct):
    """
    One object of a ListObjectsV2 answer.

    Attributes:
        key (str): Full key of the object in the bucket
        size (int): Size of the object in bytes
        etag (str): Normalized ETag of the object, '' when the answer had none
        last_modified (float): Unix time of the object from LastModified
    """

    key: str
    size: int
    etag: str = ''
    last_modified: float = 0.0


class CosListing(msgspec.Struct):
    """
    The parsed answer of one listing operation, every page followed.

    Attributes:
        entries (List[CosEntry]): The objects of the listing, in page order
        server_date (float): Unix time of the Date header of the first page,
            0.0 when the answer carried no usable Date
    """

    entries: List[CosEntry]
    server_date: float = 0.0


class CosPage(msgspec.Struct):
    """
    The parsed answer of one page of a ListObjectsV2 request.

    Attributes:
        entries (List[CosEntry]): The objects of the page, in answer order
        truncated (bool): True when another page follows
        next_token (str): Continuation token of the next page, '' when the
            page is the last one
        server_date (float): Unix time of the Date header of the answer, 0.0
            when the answer carried no usable Date
    """

    entries: List[CosEntry]
    truncated: bool = False
    next_token: str = ''
    server_date: float = 0.0


class CosApi:
    """
    The COS bucket API of one credential, over AsyncHttpClient.

    An instance is bound to a bucket and a region (or an explicit endpoint for a
    fake service); every key it takes is relative to the bucket root. The client
    is created on the first request and shared by every task; an injected client
    belongs to the caller and is never closed by aclose().

    Attributes:
        bucket (str): Name of the bucket
        region (str): Region of the bucket
        scheme (str): 'https', or 'http' for a local endpoint of a test
        host (str): Host of the requests, without the port
        port (int): Port of the requests, None when the url names none
        timeout (float): Read/write timeout of one request in seconds
        concurrency (int): Requests in flight at once across every operation
    """

    MAX_PUT_SIZE = MAX_PUT_SIZE
    PAGE_SIZE = PAGE_SIZE

    def __init__(
            self, bucket, region, secret_id, secret_key, token=None, endpoint=None,
            client=None, clock=time.time, concurrency=None, timeout=DEFAULT_TIMEOUT):
        """
        Args:
            bucket (str): Name of the bucket, e.g. 'alasio-1250000000'
            region (str): Region of the bucket, e.g. 'ap-shanghai'
            secret_id (str): SecretId of the credential
            secret_key (str): SecretKey of the credential, never rendered
            token (str): Session token of a temporary credential. Defaults to
                None
            endpoint (str): Endpoint of the bucket, e.g. a local fake server of
                the tests. Defaults to None: https and the myqcloud host of the
                bucket and the region
            client (AsyncHttpClient | httpx2.AsyncClient): Injected client, the
                API sends its requests with it and never closes it. Defaults to
                None: the API creates its client on the first request
            clock (Callable[[], float]): Source of the request time of the
                signature, frozen in tests. Defaults to time.time
            concurrency (int | dict): Overrides of the default concurrency
                dictionary of the channel, at least 1; see DEFAULT_CONCURRENCY
                and Limiter. Defaults to None: DEFAULT_CONCURRENCY
            timeout (float): Read/write timeout of one request in seconds.
                Defaults to DEFAULT_TIMEOUT

        Raises:
            ValueError: If a required argument is empty, an endpoint is not
                usable or the concurrency or the timeout is not usable
        """
        if not bucket:
            raise ValueError('COS bucket is empty')
        if not region:
            raise ValueError('COS region is empty')
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            raise ValueError(f'COS timeout is not a number: "{timeout}"') from None
        if timeout <= 0:
            raise ValueError(f'COS timeout must be positive: {timeout}')
        self.timeout = timeout
        # one limiter for every operation of the channel, see DEFAULT_CONCURRENCY
        self._limiter = Limiter(DEFAULT_CONCURRENCY, overrides=concurrency)
        self.concurrency = self._limiter.default_limit
        self.bucket = bucket
        self.region = region
        self.scheme, self.host, self.port = parse_endpoint(endpoint, bucket, region)
        # the url every request is built from: the scheme, the host and the port
        # are assembled by yarl, so an ipv6 host, a port and the default port of
        # the scheme need no string arithmetic here, and the path of a request
        # replaces the '/' of this base
        self._base = URL.build(scheme=self.scheme, host=self.host, port=self.port, path='/')
        self._signer = CosSigner(secret_id, secret_key, token=token, clock=clock)
        self._client = AsyncHttpClient(client)

    @property
    def authority(self):
        """
        The value of the Host header: the host with the port when it is not the
        standard one of the scheme, e.g.
        'alasio-1250000000.cos.ap-shanghai.myqcloud.com' or '127.0.0.1:53124'.

        Returns:
            str: Authority of the base url, the same bytes the signature signs
        """
        return self._base.raw_authority

    async def aclose(self):
        """
        Close the client of this API when the API created it.
        """
        await self._client.aclose()

    # ------------------------------------------------------------------
    # the operations of the COS API
    # ------------------------------------------------------------------

    async def list_page(self, prefix='', page_size=None, continuation_token=None):
        """
        One page of ListObjectsV2.

        A single HTTP request for at most page_size keys, with the
        continuation token of the previous page when one was given. The caller
        follows the token when truncated is True; keys outside the prefix and
        folder placeholders are reported as they arrived.

        Args:
            prefix (str): Key prefix to list, '' for the whole bucket. Defaults
                to ''
            page_size (int): Keys per page, PAGE_SIZE when None. Defaults to
                None
            continuation_token (str): Token of the previous page, None or ''
                for the first page. Defaults to None

        Returns:
            CosPage: The entries, truncation flag, next token and Date of the
                answer

        Raises:
            CosError: If the request fails or answers an unusable page, or
                echoes the continuation token it was given
            ValueError: If the page size is not a positive integer
        """
        page_size = self._resolve_page_size(page_size)
        params = {'list-type': '2', 'max-keys': str(page_size)}
        if prefix:
            params['prefix'] = prefix
        sent = continuation_token or None
        if sent:
            params['continuation-token'] = sent

        async def attempt():
            async with self._limiter.get_default():
                return await self._request('GET', '', params=params)

        response = await self._retry_request('GET', '', attempt, params=params)
        entries, truncated, token, date = self._parse_listing(response)
        if truncated and token == sent:
            # the page names the token it was asked with: the next request
            # would return the same page again, forever. A caller that keeps
            # walking would grow the result until the process is killed
            raise CosError(
                f'LIST answered the continuation token it was given '
                f'("{sent}") again, so the pages would never end')
        return CosPage(
            entries=entries,
            truncated=truncated,
            next_token=token or '',
            server_date=date,
        )

    async def list(self, prefix='', page_size=None, on_progress=None):
        """
        Every object of a bucket prefix, following the pages of ListObjectsV2.

        A listing of COS is a page of at most page_size keys; the pages are
        followed with the continuation token of the previous one. Keys outside
        the prefix and folder placeholders are reported to the caller as they
        arrived: filtering them is the concern of the store layer.

        Args:
            prefix (str): Key prefix to list, '' for the whole bucket. Defaults
                to ''
            page_size (int): Keys per page, PAGE_SIZE when None. Defaults to None
            on_progress (Callable[[], None]): Called right before every page
                request. None when the caller needs no progress. Defaults to
                None

        Returns:
            CosListing: The entries and the Date of the first page

        Raises:
            CosError: If a page fails or does not parse, or a continuation token
                does not advance
        """
        page_size = self._resolve_page_size(page_size)
        entries = []
        server_date = None
        token = None
        while True:
            if on_progress is not None:
                on_progress()
            page = await self.list_page(
                prefix, page_size=page_size, continuation_token=token)
            if server_date is None:
                server_date = page.server_date
            entries.extend(page.entries)
            if not page.truncated:
                break
            token = page.next_token
        return CosListing(
            entries=entries,
            server_date=server_date if server_date is not None else 0.0,
        )

    def _resolve_page_size(self, page_size):
        """
        Validate the page size of a ListObjectsV2 request.

        Args:
            page_size (int): Keys per page, PAGE_SIZE when None

        Returns:
            int: Positive number of keys per page

        Raises:
            ValueError: If the value is not a positive integer
        """
        page_size = self.PAGE_SIZE if page_size is None else page_size
        try:
            page_size = int(page_size)
        except (TypeError, ValueError):
            raise ValueError(f'COS page size is not an integer: "{page_size}"') from None
        if page_size < 1:
            raise ValueError(f'COS page size must be positive: {page_size}')
        return page_size

    async def head(self, key, on_progress=None):
        """
        Read the metadata of one object with a single HEAD.

        The store reads it to prove a written object whose ETag is not an MD5:
        the CRC64 of the stored object is compared with the one the PUT
        answered, so a reader sees the object that was written without
        downloading it. The state of a whole workspace is one listing (see
        list()), this is the one object request.

        Args:
            key (str): Key of the object relative to the bucket root
            on_progress (Callable[[], None]): Called once right before the first
                HEAD request is sent, after the channel limiter is acquired.
                Defaults to None

        Returns:
            ObjectInfo: Size, MD5, Last-Modified and the CRC64 of the object

        Raises:
            ValueError: If the key is not a plain relative path
            CosError: If the request fails or the answer is unusable
        """
        validate_relative(key)
        started = False

        def report_request():
            nonlocal started
            if started:
                return
            started = True
            if on_progress is not None:
                on_progress()

        async def attempt():
            async with self._limiter.get_default():
                report_request()
                return await self._request('HEAD', key)

        response = await self._retry_request('HEAD', key, attempt)
        return self._info_from_headers(response, key)

    async def get(self, key):
        """
        Read one object.

        Args:
            key (str): Key of the object relative to the bucket root

        Returns:
            bytes: Content of the object

        Raises:
            ValueError: If the key is not a plain relative path
            CosError: If the read fails
        """
        validate_relative(key)

        async def attempt():
            async with self._limiter.get_default():
                return await self._request('GET', key)

        response = await self._retry_request('GET', key, attempt)
        return response.content

    async def put(self, key, file, size, md5, content_type=None, cache_control=None, on_progress=None):
        """
        Write one object with a single PUT.

        Each attempt opens the file again, reads it through a new chunk
        iterable and signs the request again. A body is consumed once: httpx
        reads an async iterable, and a generator that was already drained yields
        nothing for the second attempt, so a retry of the same body would send
        zero bytes while it still declares the original Content-Length (measured
        on httpx2 2.12.0, for the sync file object and for the async iterable
        alike). That is why the retry runs through AsyncHttpClient.retry()
        around a single-shot request: the client retries the attempt, not the
        already consumed body.

        Args:
            key (str): Key of the object relative to the bucket root
            file (str): Path of the local file to send
            size (int): Size of the file in bytes
            md5 (str): Lowercase hex MD5 of the content
            content_type (str): Content-Type of the object, DEFAULT_CONTENT_TYPE
                when None. Defaults to None
            cache_control (str): Cache-Control of the object, unset when None.
                Defaults to None
            on_progress (Callable[[], None]): Called once right before the local
                file of the first attempt is opened, after the channel limiter
                is acquired. Defaults to None

        Returns:
            ObjectInfo: What the server reports about the written object

        Raises:
            ValueError: If the key is not a plain relative path
            CosError: If the write fails: an object larger than the single PUT
                limit, a digest or a length the request cannot carry, a file
                that changed between the read of its digest and the upload, or
                a BadDigest answer of the server
        """
        validate_relative(key)
        describe = self._describe(key)
        if size < 0:
            raise CosError(f'Size of "{describe}" is negative: {size}')
        if size > self.MAX_PUT_SIZE:
            raise CosError(
                f'Object "{describe}" is {size} bytes, larger than the single PUT '
                f'limit of {self.MAX_PUT_SIZE}; a multipart upload is not supported'
            )
        try:
            content_md5 = base64.b64encode(bytes.fromhex(md5)).decode('ascii')
        except (TypeError, ValueError):
            raise CosError(
                f'MD5 of "{describe}" is not a hex string: "{md5}"') from None
        headers = {
            'Content-Length': str(size),
            'Content-MD5': content_md5,
            'Content-Type': content_type or DEFAULT_CONTENT_TYPE,
        }
        if cache_control:
            headers['Cache-Control'] = cache_control
        attempts = self._client.REQUEST_ATTEMPTS
        url = str(self._url(key))
        upload_started = False

        def report_upload():
            nonlocal upload_started
            if upload_started:
                return
            upload_started = True
            if on_progress is not None:
                on_progress()

        async def attempt():
            async with self._limiter.get_default():
                report_upload()
                return await self._put_attempt(key, file, size, headers)

        try:
            response = await self._client.retry(url, attempt, attempts)
        except httpx2.HTTPStatusError as e:
            raise self._cos_error(key, e.response) from None
        except httpx2.TransportError as e:
            raise CosError(
                f'PUT of "{describe}" failed after {attempts} attempts: '
                f'{stringify_event(e)}') from None
        return await self._put_result(response, key, size)

    async def delete(self, key, on_progress=None):
        """
        Delete one object.

        The success status of the DELETE is returned as it arrived. COS answers
        204 to a DELETE of a key that does not exist as well (deletion is
        idempotent); an S3 compatible endpoint may answer 404, which the store
        layer treats as a success.

        Args:
            key (str): Key of the object relative to the bucket root
            on_progress (Callable[[], None]): Called once right before the first
                DELETE request is sent, after the channel limiter is acquired.
                Defaults to None

        Returns:
            int: The success status of the DELETE (200 or 204)

        Raises:
            ValueError: If the key is not a plain relative path
            CosError: If the delete fails
        """
        validate_relative(key)
        started = False

        def report_delete():
            nonlocal started
            if started:
                return
            started = True
            if on_progress is not None:
                on_progress()

        async def attempt():
            async with self._limiter.get_default():
                report_delete()
                return await self._request('DELETE', key)

        response = await self._retry_request('DELETE', key, attempt)
        return response.status_code

    # ------------------------------------------------------------------
    # URLs and headers
    # ------------------------------------------------------------------

    def _describe(self, key):
        """
        Name a key of the API in a message.

        Args:
            key (str): Key relative to the bucket root, '' for the bucket itself

        Returns:
            str: The key, or the bucket name for the bucket itself
        """
        return key or self.bucket

    def _url(self, key, params=None):
        """
        Build the url of a request.

        yarl assembles the scheme, the host, the port, the path and the query:
        no string is joined here, and the standard port of the scheme is dropped
        on its own. The path is handed over already escaped (see encode_key), so
        nothing is escaped twice.

        Args:
            key (str): Full key of the object, '' for the bucket itself
            params (dict): Query parameters. Defaults to None

        Returns:
            URL: Url of the request
        """
        url = self._base
        if key:
            url = url.with_path('/' + encode_key(key), encoded=True)
        if params:
            # sorted, because the signature covers the parameters in name order
            url = url.with_query(sorted(params.items()))
        return url

    def _prepare(self, method, key, params=None, headers=None):
        """
        Build the url and the headers of a signed request.

        The two halves are built from the same key but are not the same string:
        the url carries the escaped path, the signature covers the decoded key.
        COS decodes the path of the request before it rebuilds the canonical
        string, so a signed escaped path is refused as soon as a key needs an
        escape at all ('a b', '中文', 'a+b'); an ascii key hides the difference,
        which is why it is stated here and covered by the tests.

        Args:
            method (str): Http method
            key (str): Full key of the object, '' for a request of the bucket
                itself
            params (dict | None): Query parameters. Defaults to None
            headers (dict | None): Request headers. Defaults to None

        Returns:
            tuple[str, dict]: The url and the headers, Authorization included
        """
        sign_path = '/' + key if key else '/'
        params = params or {}
        headers = dict(headers or {})
        headers['Host'] = self.authority
        if self._signer.token:
            # a x-cos-* header: it is signed like every other one, so a
            # temporary credential never sends an unsigned token
            headers['X-Cos-Security-Token'] = self._signer.token
        headers['Authorization'] = self._signer.authorization(method, sign_path, params, headers)
        return str(self._url(key, params)), headers

    def _request_timeout(self):
        """
        The httpx timeout of one request.

        Returns:
            httpx2.Timeout: Short connect/pool budget and the transfer budget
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

    async def _request(self, method, key, params=None, headers=None, **kwargs):
        """
        Send one request attempt and return its response.

        The retry loop and the channel limiter belong to the API method that
        owns the operation: each attempt enters the limiter around this call
        and AsyncHttpClient.retry() repeats the attempt with a backoff outside
        the limiter. A status error is raised as the HTTP status error and
        mapped to CosError by _retry_request(); a transport error is raised
        for the retry loop to retry.

        Args:
            method (str): Http method
            key (str): Full key of the object, '' for a request of the bucket
                itself
            params (dict): Query parameters. Defaults to None
            headers (dict): Request headers. Defaults to None
            **kwargs: Any other argument of AsyncHttpClient.request_once()

        Returns:
            httpx2.Response: The response of the attempt

        Raises:
            httpx2.HTTPError: If the request fails or the server refuses it
        """
        url, signed = self._prepare(method, key, params, headers)
        timeout = kwargs.pop('timeout', None) or self._request_timeout()
        return await self._client.request_once(
            method, url, headers=signed, timeout=timeout, **kwargs)

    async def _retry_request(self, method, key, attempt, params=None):
        """
        Run one request attempt under the shared retry loop and map failures.

        The attempt is called once per try and owns the channel limiter; the
        wait between tries happens outside the limiter.

        Args:
            method (str): Http method, for the failure message
            key (str): Full key of the object, '' for the bucket itself
            attempt (Callable[[], Awaitable[httpx2.Response]]): One attempt
            params (dict): Query parameters of the request, for the log url.
                Defaults to None

        Returns:
            httpx2.Response: The response of the attempt that succeeded

        Raises:
            CosError: If the server refuses the request or the retries are
                exhausted
        """
        url = str(self._url(key, params))
        attempts = self._client.REQUEST_ATTEMPTS
        try:
            return await self._client.retry(url, attempt, attempts)
        except httpx2.HTTPStatusError as e:
            raise self._cos_error(key, e.response) from None
        except httpx2.TransportError as e:
            raise CosError(
                f'{method} of "{self._describe(key)}" failed after {attempts} attempts: '
                f'{stringify_event(e)}') from None

    async def _put_attempt(self, key, file, size, headers):
        """
        Run one PUT attempt with a fresh open of the local file.

        The request is single-shot (attempts=1): put() runs this method under
        the shared retry loop of AsyncHttpClient.retry(), which calls it again
        with a fresh open and a fresh signature on the next attempt. The status
        of the answer is classified by the client: a non-2xx status raises
        HTTPStatusError and a transport failure raises TransportError.

        Args:
            key (str): Key of the object relative to the bucket root
            file (str): Path of the local file
            size (int): Declared size in bytes
            headers (dict): Request headers of the PUT

        Returns:
            httpx2.Response: The answer of the server

        Raises:
            CosError: If the open file does not have the declared size
            httpx2.HTTPError: If the request fails or the server refuses it
        """
        describe = self._describe(key)
        async with await AtomicFile.open(file, 'rb') as f:
            # the size of the open file, not a stat of the path: one lookup
            # instead of two, and the value cannot change between the check
            # and the read (a file replaced in that window would be declared
            # with one length and read with another, which the http stack
            # reports as a broken transfer and the loop retries again)
            actual = (await f.stat()).st_size
            if actual != size:
                raise CosError(
                    f'Size of "{describe}" is declared {size} bytes, '
                    f'the file has {actual}')
            # signed per attempt: a retry after a wait must not carry a
            # signature that has aged out
            url, signed = self._prepare('PUT', key, headers=headers)
            # AsyncHttpClient.request() with attempts=1: the shared status
            # handling raises a non-2xx answer; the outer retry() of put()
            # opens the file and signs again for the next attempt
            return await self._client.request(
                'PUT', url, headers=signed, content=f.read_chunks(),
                timeout=self._request_timeout(), attempts=1)

    # ------------------------------------------------------------------
    # answers
    # ------------------------------------------------------------------

    def _cos_error(self, key, response):
        """
        Build the error of a refused request from its status and error body.

        The error document of COS is an xml of <Error><Code>...</Code>
        <Message>...</Message></Error>; the code is the part a caller can act on
        (a missing key, a missing bucket, a denied policy, a signature of a clock
        that is off). The body of a signature error also echoes the canonical
        string, which holds no secret but is noise in a log: only Code and
        Message are read.

        Args:
            key (str): Key of the request, '' for the bucket itself
            response (httpx2.Response): The refused response

        Returns:
            CosError: The error carrying the status and the code of the answer
        """
        status = response.status_code
        code, message = self._parse_error(response)
        name = self._describe(key)
        detail = str(status)
        if code:
            detail += f' {code}'
        if message:
            detail += f': {message}'
        if code == 'BadDigest':
            detail += ' (the local file changed while it was being uploaded)'
        elif code in ('SignatureDoesNotMatch', 'InvalidAccessKeyId', 'AccessDenied'):
            detail += (
                ' (check the sub account policy of the bucket prefix and the clock'
                ' of this machine, a signature is valid for a limited time)')
        return CosError(f'Request of "{name}" failed: {detail}', status=status, code=code)

    @staticmethod
    def _parse_error(response):
        """
        Read the Code and the Message of an error document.

        A streamed request that fails was never read: its body is not available
        here, and the status is the part of the answer that names the failure.

        Args:
            response (httpx2.Response): The refused response

        Returns:
            tuple[str, str]: (code, message), (None, None) when the response
                carries no error document, e.g. the empty body of a HEAD
        """
        try:
            content = response.content
        except httpx2.ResponseNotRead:
            # the answer of a streamed request: the body was never read, and
            # the stream is closed by the time the error is mapped
            return None, None
        if not content:
            return None, None
        import xml.etree.ElementTree as ElementTree

        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError:
            # not an error document: a proxy page or a broken answer, only the
            # status is trusted
            return None, None
        strip_namespaces(root)
        code = root.findtext('Code')
        message = root.findtext('Message')
        if message:
            message = message.strip()[:200]
        return code, message

    def _parse_listing(self, response):
        """
        Read one page of a ListObjectsV2 answer.

        Args:
            response (httpx2.Response): The answer of the page

        Returns:
            tuple[list, bool, str, float]: (entries, IsTruncated,
                NextContinuationToken, [Date]) of the page

        Raises:
            CosError: If the document does not parse or is truncated without a
                token to continue with
        """
        import xml.etree.ElementTree as ElementTree

        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError as e:
            raise CosError(f'LIST returned malformed xml: {e}') from None
        strip_namespaces(root)

        entries = []
        for element in root.findall('Contents'):
            key = element.findtext('Key')
            if not key:
                continue
            entries.append(self._entry_from_element(element, key))

        truncated = (root.findtext('IsTruncated') or '').strip().lower() == 'true'
        token = root.findtext('NextContinuationToken') or None
        if truncated and not token:
            raise CosError('LIST is truncated but carries no NextContinuationToken')
        return entries, truncated, token, parse_http_date(response.headers.get('Date'))

    @staticmethod
    def _entry_from_element(element, key):
        """
        Read one CosEntry of a Contents element of a listing.

        Args:
            element (ElementTree.Element): A Contents element
            key (str): Key of the element, for the message of a broken value

        Returns:
            CosEntry: Size, ETag and LastModified of the object

        Raises:
            CosError: If a value of the element is missing or not a timestamp
        """
        try:
            size = int(element.findtext('Size'))
        except (TypeError, ValueError):
            raise CosError(f'LIST reports no usable size for "{key}"') from None
        try:
            last_modified = parse_iso8601(element.findtext('LastModified'))
        except ValueError as e:
            raise CosError(f'LIST reports an unusable LastModified for "{key}": {e}') from None
        return CosEntry(
            key=key,
            size=size,
            etag=normalize_etag(element.findtext('ETag')) or '',
            last_modified=last_modified,
        )

    def _info_from_headers(self, response, key):
        """
        Read the ObjectInfo of a HEAD answer.

        Args:
            response (httpx2.Response): The answer
            key (str): Key of the object, for the message of a broken answer

        Returns:
            ObjectInfo: Size, MD5, LastModified and checksum of the object

        Raises:
            CosError: If the answer carries no size or no ETag
        """
        size = response.headers.get('Content-Length')
        etag = normalize_etag(response.headers.get('ETag'))
        if size is None or not etag:
            raise CosError(
                f'Answer for "{self._describe(key)}" carries no '
                f'Content-Length or ETag: {dict(response.headers)}'
            )
        try:
            size_value = int(size)
        except ValueError:
            size_value = -1
        if size_value < 0:
            # a broken answer, not a transport failure: the size is read here
            # rather than after the call, so a proxy page or a truncated
            # header reads as what it is instead of as a ValueError
            raise CosError(
                f'Answer for "{self._describe(key)}" carries an unusable '
                f'Content-Length: "{size}"')
        last_modified = parse_http_date(response.headers.get('Last-Modified'))
        if last_modified is None:
            last_modified = parse_http_date(response.headers.get('Date'))
        return ObjectInfo(
            size=size_value,
            last_modified=last_modified if last_modified is not None else time.time(),
            md5=md5_from_etag(etag),
            checksum=response.headers.get(CRC64_HEADER, ''),
        )

    async def _put_result(self, response, key, size):
        """
        Read the ObjectInfo of a successful PUT.

        The ETag of a single PUT is the MD5 of the content; a server that does
        not answer it (the S3 protocol allows it) costs one HEAD, which is
        cheaper than a listing of the whole prefix.

        The last_modified of this answer is the Date of the response, not the
        moment the object was written: the two can differ by a second, because
        the write lands before the answer is stamped (measured against the
        bucket). A caller that needs the age of the object reads it from a
        listing or from head(), the two answers that report the write; the
        core flow does exactly that and never uses the value of a put().

        Args:
            response (httpx2.Response): The answer of the PUT
            key (str): Key of the object relative to the bucket root
            size (int): Size of the file that was sent

        Returns:
            ObjectInfo: Size, MD5, LastModified and the CRC64 of the object

        Raises:
            CosError: If the answer carries no ETag and the HEAD fails
        """
        etag = normalize_etag(response.headers.get('ETag'))
        if not etag:
            return await self.head(key)
        last_modified = parse_http_date(response.headers.get('Date'))
        return ObjectInfo(
            size=size,
            last_modified=last_modified if last_modified is not None else time.time(),
            md5=md5_from_etag(etag),
            checksum=response.headers.get(CRC64_HEADER, ''),
        )
