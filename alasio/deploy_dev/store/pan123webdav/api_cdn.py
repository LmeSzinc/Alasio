"""
The 123pan direct-link API layer: read the MD5 of a stored object.

The public direct link of an account is an unauthenticated URL of the form
`https://vip.123pan.cn/{uid}/pack/{workspace}/{relative path}`. It answers 302
to a stable CDN address whose path is the same and whose body is the stored
object. The response carries only the content bytes (`content-length`,
`last-modified`, `accept-ranges`, no ETag and no digest header), so the content
is proven by reading it and hashing the bytes.

This module wraps the HTTP operations of the direct link and nothing above it:

- builds the percent-encoded URL of a key relative to the direct-link root
  (the root includes the uid and the `pack/` collection);
- follows the redirects with the http client without sending any
  credential, with the shared retry loop and retryable statuses of
  WebDavHttpClient;
- streams the body into an MD5 hasher chunk by chunk, so the file never
  accumulates in memory;
- bounds the body by max_bytes before reading it and while streaming it, so a
  caller that reads back small objects cannot be made to download a large one;
- reports a 403 carrying code 1023 as Pan123CdnUnavailable: on 123pan that
  status is both a missing object and a direct link that cannot serve it, so it
  is never an ObjectNotFound of the store layer;
- keeps its own concurrency limiter: the direct link is not the WebDAV origin
  and the two budgets are measured separately until a shared limit is proved.
"""

import hashlib
from typing import Optional

import httpx2
import msgspec
from msgspecerror import load_json_with_default

from alasio.deploy_dev.store._base import Limiter, StoreError
from alasio.deploy_dev.store.pan123webdav.client import CdnHttpClient
from alasio.deploy_dev.store.pan123webdav.utils import encode_key, parse_base_url, validate_relative
from alasio.logger.utils import stringify_event

# the connect budget stays short, the read budget covers one object over a slow
# link; this timeout belongs to one direct-link read and is separate from the
# WebDAV TimeoutSeconds, which covers a single PUT of a large object
CONNECT_TIMEOUT = 5.0
DEFAULT_READBACK_TIMEOUT = 30.0

# the direct link is not held to the 5 req/s GET limit of the WebDAV origin
# (measured 610-709 HEAD req/s), so the channel has one flow-concurrency budget
DEFAULT_CONCURRENCY = {
    'default': 8,
}

# the code of the 123pan JSON answer for a missing or unavailable direct-link
# object: 403 + code 1023 covers a missing key, a disabled link and a broken path
UNAVAILABLE_CODE = 1023

# how much of a 403 JSON answer is read to find its code
ERROR_BODY_LIMIT = 4096


class _CdnErrorBody(msgspec.Struct):
    """
    The JSON body of a 403 answer of the direct link.

    Attributes:
        code (int): Code of the answer, None when the body carries none
        message (str): Message of the answer, '' when absent
    """

    code: Optional[int] = None
    message: str = ''


class Pan123CdnError(StoreError):
    """
    Raised when a direct-link download fails.

    The message names the key and what the server answered, never a credential
    (the direct link sends none). The attributes carry the status and the JSON
    code when the answer had them.

    Attributes:
        status (int): Http status of the answer, None when no status arrived
        code (int): Code of the JSON error body of 123pan, None when absent
    """

    def __init__(self, message, status=None, code=None):
        """
        Args:
            message (str): Description of the failure
            status (int): Http status of the answer. Defaults to None
            code (int): Code of the JSON error body. Defaults to None
        """
        super().__init__(message)
        self.status = status
        self.code = code


class Pan123CdnUnavailable(Pan123CdnError):
    """
    Raised when the direct link cannot serve the object right now.

    123pan answers 403 with code 1023 for a missing object, a disabled direct
    link and a path the CDN refuses; the caller falls back to the WebDAV digest
    rather than treating the answer as a missing key.
    """


class Pan123CdnApi:
    """
    The direct-link API of one 123pan account, over AsyncHttpClient.

    An instance is bound to the root of the direct links, e.g.
    'https://vip.123pan.cn/1815343254/pack'. Every key it takes is relative to
    that root and is percent-encoded segment by segment. The link is public:
    no authorization header is sent on any hop.

    Attributes:
        base_url (str): Normalized direct-link root, no trailing slash
        origin (str): Scheme and authority of the root
        timeout (float): Read/write timeout of one request in seconds
        concurrency (dict): Operation name -> requests in flight at once
        default_concurrency (int): Requests in flight at once across the API
    """

    def __init__(
            self, base_url, client=None, timeout=DEFAULT_READBACK_TIMEOUT, concurrency=None):
        """
        Args:
            base_url (str): Root URL of the direct links, e.g.
                'https://vip.123pan.cn/1815343254/pack'
            client (AsyncHttpClient | httpx2.AsyncClient): Injected client, the
                API sends its requests with it and never closes it. Defaults to
                None: the client is created on the first request
            timeout (float): Read/write timeout of one request in seconds.
                Defaults to DEFAULT_READBACK_TIMEOUT
            concurrency (dict | int): Overrides of DEFAULT_CONCURRENCY, a
                mapping with the 'default' entry or an integer limit of the
                whole API. Defaults to None: DEFAULT_CONCURRENCY

        Raises:
            ValueError: If the base URL, the timeout or the concurrency is not
                usable
        """
        origin, base_path = parse_base_url(base_url, label='CDN')
        self.origin = origin
        self.base_url = origin + base_path
        self._base_path = base_path
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            raise ValueError(f'CDN timeout is not a number: "{timeout}"') from None
        if timeout <= 0:
            raise ValueError(f'CDN timeout must be positive: {timeout}')
        self.timeout = timeout
        self._limiter = Limiter(DEFAULT_CONCURRENCY, overrides=concurrency)
        self.concurrency = self._limiter.limits
        self.default_concurrency = self._limiter.default_limit
        self._client = CdnHttpClient(client)

    async def aclose(self):
        """
        Close the client of this API when the API created it.
        """
        await self._client.aclose()

    # ------------------------------------------------------------------
    # the direct-link operation
    # ------------------------------------------------------------------

    async def md5(self, key, max_bytes, expected_size=None):
        """
        Read one object through its public direct link and return its MD5.

        The first GET goes to the direct-link root and answers 302 to the
        stable CDN address; the redirect chain is followed by the http client
        without sending any credential. The final 200 is streamed into an MD5
        hasher chunk by chunk, so the object never accumulates in memory. A
        body larger than max_bytes is refused before reading when
        Content-Length declares it, and while streaming otherwise.

        Rate limit: the direct link is not held to the WebDAV GET limit of
        about 5 req/s; the sustained rate is limited by the caller side
        limiter of this API (DEFAULT_CONCURRENCY), not by the WebDAV limiter.
        The retry loop is the shared one of AsyncHttpClient: a transport error
        or a retryable status (408, 423, 429, 5xx) repeats the attempt; a 403,
        404 or another 4xx is the answer of the server and is not retried.

        Args:
            key (str): Key relative to the direct-link root, e.g.
                'Author_Repo/v1/data.bin'
            max_bytes (int): Maximum number of bytes accepted for the body
            expected_size (int): Expected number of bytes of the body, e.g.
                the size a listing reported; when given the response
                Content-Length and the streamed count must both equal it.
                Defaults to None

        Returns:
            str: Lowercase hex MD5 of the object bytes

        Raises:
            ValueError: If the key is not a usable relative path, max_bytes is
                not a non-negative integer or expected_size is not a
                non-negative integer
            Pan123CdnUnavailable: If the direct link answers 403 with code 1023
            Pan123CdnError: If the download fails, the answer is not 200, the
                body exceeds max_bytes, its length differs from Content-Length
                or from expected_size
        """
        validate_relative(key)
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
            raise ValueError(f'max_bytes must be an integer: {max_bytes!r}')
        if max_bytes < 0:
            raise ValueError(f'max_bytes must be non-negative: {max_bytes}')
        if expected_size is not None:
            if isinstance(expected_size, bool) or not isinstance(expected_size, int):
                raise ValueError(f'expected_size must be an integer: {expected_size!r}')
            if expected_size < 0:
                raise ValueError(f'expected_size must be non-negative: {expected_size}')
        current = self.url_for_key(key)
        headers = {'Accept-Encoding': 'identity'}
        attempts = self._client.REQUEST_ATTEMPTS
        captured = {}

        async def consume(response):
            """
            Capture the error body of a 403, or stream the bytes of a 200
            into an MD5 hasher.

            Args:
                response (httpx2.Response): The open streamed response
            """
            status = response.status_code
            captured['status'] = status
            if status == 403:
                captured['forbidden_body'] = await _read_limited_body(
                    response, ERROR_BODY_LIMIT)
                return
            if status != 200:
                return
            declared = _content_length(response.headers.get('content-length'))
            if declared is not None and declared > max_bytes:
                captured['too_large'] = declared
                return
            if expected_size is not None and declared is not None and declared != expected_size:
                captured['size_mismatch'] = (declared, expected_size)
                return
            hasher = hashlib.md5()
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    captured['too_large'] = total
                    return
                hasher.update(chunk)
            if declared is not None and total != declared:
                captured['length_mismatch'] = (total, declared)
                return
            if expected_size is not None and total != expected_size:
                captured['size_mismatch'] = (total, expected_size)
                return
            captured['digest'] = hasher.hexdigest()

        async def attempt():
            """
            Run one streamed GET attempt under the concurrency limiter.
            """
            captured.clear()
            async with self._limiter.get_default():
                await self._client.stream_once(
                    current, consume, headers=headers,
                    timeout=self._request_timeout(), follow_redirects=True)

        try:
            await self._client.retry(current, attempt, attempts)
        except Pan123CdnError:
            raise
        except httpx2.HTTPStatusError as e:
            raise self._status_error(key, e.response) from None
        except httpx2.TooManyRedirects as e:
            raise Pan123CdnError(
                f'GET of "{key}" failed: too many redirects ({stringify_event(e)})'
            ) from None
        except httpx2.TransportError as e:
            raise Pan123CdnError(
                f'GET of "{key}" failed after {attempts} attempts: '
                f'{stringify_event(e)}') from None

        status = captured.get('status')
        if status == 403:
            raise self._forbidden_error(key, captured.get('forbidden_body', b''))
        if status == 200:
            if 'too_large' in captured:
                raise Pan123CdnError(
                    f'GET of "{key}" body is {captured["too_large"]} bytes, '
                    f'exceeds the readback limit of {max_bytes} bytes',
                    status=status)
            if 'length_mismatch' in captured:
                actual, declared = captured['length_mismatch']
                raise Pan123CdnError(
                    f'GET of "{key}" returned {actual} bytes, Content-Length declared '
                    f'{declared}', status=status)
            if 'size_mismatch' in captured:
                actual, expected = captured['size_mismatch']
                raise Pan123CdnError(
                    f'GET of "{key}" body is {actual} bytes, expected {expected}',
                    status=status)
            return captured['digest']
        raise Pan123CdnError(
            f'GET of "{key}" answered an unexpected status {status}', status=status)

    # ------------------------------------------------------------------
    # URLs and errors
    # ------------------------------------------------------------------

    def url_for_key(self, key):
        """
        Build the absolute URL of a key on the direct-link root.

        Args:
            key (str): Key without a leading slash

        Returns:
            str: Absolute URL with every segment percent-encoded

        Raises:
            ValueError: If the key is not a plain relative path
        """
        if key:
            validate_relative(key)
        encoded = encode_key(key)
        path = self._base_path
        if encoded:
            path = f'{path}/{encoded}' if path else '/' + encoded
        if not path:
            path = '/'
        return self.origin + path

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

    def _forbidden_error(self, key, body):
        """
        Build the error of a 403 answer from its JSON body.

        Args:
            key (str): Key of the object
            body (bytes): Bounded body of the 403 answer

        Returns:
            Pan123CdnError: Pan123CdnUnavailable when the JSON code is 1023,
                another Pan123CdnError otherwise
        """
        payload, _ = load_json_with_default(body, _CdnErrorBody)
        code = payload.code
        message = payload.message
        detail = f'GET of "{key}" answered 403'
        if message:
            detail += f': {message}'
        if code is not None:
            detail += f' (code {code})'
        if code == UNAVAILABLE_CODE:
            return Pan123CdnUnavailable(detail, status=403, code=code)
        return Pan123CdnError(detail, status=403, code=code)

    def _status_error(self, key, response):
        """
        Build the error of a refused or failed status answer.

        Args:
            key (str): Key of the object
            response (httpx2.Response): The refused answer

        Returns:
            Pan123CdnError: The error carrying the status of the answer
        """
        status = response.status_code
        detail = str(status)
        reason = getattr(response, 'reason_phrase', '') or ''
        if reason:
            detail += f' {reason}'
        return Pan123CdnError(f'GET of "{key}" failed: {detail}', status=status)


def _content_length(value):
    """
    Parse a Content-Length header.

    Args:
        value (str): Header value, None when absent

    Returns:
        int: The declared length, None when missing or not a non-negative integer
    """
    if not value:
        return None
    try:
        length = int(value)
    except (TypeError, ValueError):
        return None
    return length if length >= 0 else None


async def _read_limited_body(response, limit):
    """
    Read the first limit bytes of a streamed response, for an error body.

    Args:
        response (httpx2.Response): Open streamed response
        limit (int): Maximum number of bytes to keep

    Returns:
        bytes: The first limit bytes of the body
    """
    chunks = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            keep = limit - (total - len(chunk))
            if keep > 0:
                chunks.append(chunk[:keep])
            break
        chunks.append(chunk)
    return b''.join(chunks)
