"""
Synchronous retrying http client: HttpClient, over a httpx2.Client.

The client of the synchronous callers of the deploy domain, e.g. the
wheel fetch of the pack server
(alasio/deploy_dev/pack_server/fetch_wheel.py). The retry policy, the
default timeout, the ownership of the client and the ignoring of the
environment of the user (no proxy is taken from it) are the shared
design of alasio/deploy/httpclient/client_base.py, see HttpClientBase. The
client itself is built by create_client(), the factory of the domain.

request() blocks the calling thread: the wait before a retry is a
time.sleep. stream() is the streamed transfer: the consumer reads the
response body (e.g. into an atomic file write) and the whole transfer is
retried on a transport error.

httpx2 is imported lazily in the places that use it: the package
resolves its own version with importlib.metadata at import time, which
the in-memory filesystem of the tests cannot answer.
"""
import time

from alasio.deploy.httpclient.client_base import HttpClientBase


class HttpClient(HttpClientBase):
    """
    Retrying synchronous http client over a httpx2.Client.

    The sync twin of AsyncHttpClient: the same retry policy, default
    timeout and ownership of the client (the shared design of base.py),
    with blocking requests for the synchronous callers.

    See create_client() for a client of the domain, request() for the
    timeout and stream() for the retried transfer.
    """

    def __init__(self, client=None):
        """
        Args:
            client (httpx2.Client | HttpClient, optional): Client to
                send the requests with, or another HttpClient whose
                client is taken: the two wrappers share one client and
                one connection pool, and the wrapper that created the
                client keeps owning it (see client). Only the client of
                the input wrapper is kept, not the wrapper itself, so
                the source can be released right after construction.
                The lifetime of an injected or taken client belongs to
                its owner (this class never closes it). Defaults to
                None: the client of this instance is created by
                create_client() on the first request and reused by
                every later one, close() closes it
        """
        if isinstance(client, HttpClient):
            # take the client of the other wrapper: the two wrappers
            # share one client and one connection pool. Only the http
            # client is kept, the wrapper itself is not referenced, so
            # the source can be released after construction
            client = client.client
        super().__init__(client)

    @classmethod
    def retry_errors(cls):
        """
        The failures of one attempt that another attempt may fix: a
        transport error of httpx2, i.e. a failure without a status code
        (dns lookup failure, connect refusal, ssl handshake failure,
        timeout, read/write error).

        Returns:
            tuple[type[BaseException], ...]: The types retried
        """
        import httpx2
        return (httpx2.TransportError,)

    @classmethod
    def create_client(cls):
        """
        Create a httpx2.Client with the options of the domain.

        The factory of the domain: the client it builds ignores the
        environment of the user (trust_env=False), so the proxy of a
        proxy tool (and the proxy of the system configuration) never
        routes a request, see the module note of base.py. The client of
        an instance is built here on the first request (see
        _get_client()), and this is the entry for a caller that needs a
        client of its own: one injected into the wrappers of the domain
        (e.g. the shared client of a backend module, see
        ServerFile.__init__) or handed to the calls that take one.

        The creation opens nothing, the first request of the client
        opens the connection.

        Returns:
            httpx2.Client: The client to send the requests with
        """
        import httpx2
        return httpx2.Client(trust_env=False)

    def _get_client(self):
        """
        The http client of this instance: the injected one, the one
        taken from another wrapper, or the client the instance creates
        with create_client() on the first request.

        The client is reused by every request of the instance, so the
        keep-alive connections of a flow are reused instead of a new
        connection pool per request. Only a client created here is
        closed by close(); an injected or taken one belongs to its
        owner. The creation itself opens nothing, the first request of
        the client opens the connection.

        Returns:
            httpx2.Client: The client to send the requests with
        """
        if self._client is None:
            self._client = self.create_client()
        return self._client

    def close(self):
        """
        Close the http client of this instance when it created one.

        An injected client is never closed: its lifetime belongs to the
        caller, see __init__. The client created here is closed with its
        keep-alive connections; a closed instance must not send another
        request (the next request raises). Closing is idempotent, the
        owner of the instance usually closes it on exit. Do not close
        while a request is in flight.
        """
        client = self._client
        if self._own_client and client is not None:
            client.close()

    def retry(self, url, attempt, attempts=HttpClientBase.REQUEST_ATTEMPTS):
        """
        Run one attempt of a request, and run it again while it fails with
        an error this client retries.

        Args:
            url (str): URL of the request, for the log of a failed attempt
            attempt (Callable[[], Any]): One attempt, called with no
                argument; it must leave nothing of a failed attempt behind,
                a retry starts from the beginning
            attempts (int): Attempts of the request. Defaults to
                REQUEST_ATTEMPTS, a single-shot request passes 1

        Returns:
            Any: What the attempt that succeeded returned

        Raises:
            Exception: The failure of the last attempt, when no attempt is
                left or the failure is not an error this client retries
        """
        retry_errors = self.retry_errors()
        for index in range(attempts):
            if index:
                # a transport error is often a one-off blip of the
                # network: wait a moment, then run the same request from
                # scratch
                time.sleep(self.RETRY_BACKOFF)
            try:
                return attempt()
            except Exception as e:
                # every failed attempt is logged; only an error of
                # retry_errors() is retried while an attempt is left
                self._log_attempt_failure(url, index, attempts, e)
                if not isinstance(e, retry_errors) or index + 1 >= attempts:
                    raise

    def request_once(self, method, url, headers=None, timeout=None, **kwargs):
        """
        Send one request attempt, without retry.

        A caller that owns the retry loop (for example a caller wrapping each
        attempt in its own concurrency limiter) calls this per attempt and
        passes the attempt to retry(). The timeout is resolved and status
        classified exactly as request().

        Args:
            method (str): Http method, e.g. 'GET'
            url (str): URL to request
            headers (dict, optional): Request headers
            timeout (float | httpx2.Timeout, optional): Request
                timeout, the default timeout of the class when not
                given, see request()
            **kwargs: Any other argument of httpx2.Client.request()

        Returns:
            httpx2.Response: The response

        Raises:
            httpx2.HTTPError: If the request fails or the server answers a
                status error
        """
        timeout = self._get_timeout(timeout)
        client = self._get_client()
        response = client.request(method, url, headers=headers, timeout=timeout, **kwargs)
        self._raise_for_status(response)
        return response

    def request(self, method, url, headers=None, timeout=None, attempts=HttpClientBase.REQUEST_ATTEMPTS, **kwargs):
        """
        Send one http request and return its response, retrying a
        transport error up to `attempts` attempts.

        The retry semantics are the shared design of base.py: only a
        transport error is retried, an http status error (4xx / 5xx) is
        the answer of the server and is classified by the caller - a
        mirror probe reads a non-2xx as "this candidate cannot serve the
        path", see SyncHttpProbe.head() - and every failed attempt is
        logged with a warning. The wait before a retry is a time.sleep,
        it blocks the calling thread.

        The timeout is the timeout of the call, or the default timeout
        of the class when the call gives none: httpx always receives it
        explicitly, the default timeout of the raw client never applies
        (see HttpClientBase).

        Args:
            method (str): Http method, e.g. 'GET'
            url (str): URL to request
            headers (dict, optional): Request headers
            timeout (float | httpx2.Timeout, optional): Request
                timeout, the default timeout of the class when not
                given: the connect/pool budget is PROBE_TIMEOUT, the
                read/write budget is longer. A given timeout replaces
                the default
            attempts (int): Attempts of the request, the retry waits
                RETRY_BACKOFF seconds. Defaults to REQUEST_ATTEMPTS, a
                single-shot request passes 1
            **kwargs: Any other argument of httpx2.Client.request(),
                passed through unchanged (e.g. follow_redirects, params,
                cookies, auth, content). An argument httpx does not know
                raises its TypeError, this wrapper adds none of its own

        Returns:
            httpx2.Response: The response

        Raises:
            httpx2.HTTPError: If the request fails: the transport error
                of the last attempt, or the status error of the server
        """
        timeout = self._get_timeout(timeout)

        def attempt():
            return self.request_once(method, url, headers=headers, timeout=timeout, **kwargs)

        return self.retry(url, attempt, attempts)

    def get(self, url, headers=None, timeout=None, attempts=HttpClientBase.REQUEST_ATTEMPTS, **kwargs):
        """
        Get a url: the GET wrapper of request(), see it for the retry,
        the timeout, the extra arguments and the raised errors.

        Args:
            url (str): URL to get
            headers (dict, optional): Request headers
            timeout (float | httpx2.Timeout, optional): Request
                timeout, the default timeout of the class when not
                given, see request()
            attempts (int): Attempts of the request. Defaults to
                REQUEST_ATTEMPTS, a single-shot request passes 1
            **kwargs: Any other argument of httpx2.Client.get(), see
                request()

        Returns:
            httpx2.Response: The response

        Raises:
            httpx2.HTTPError: If the request fails
        """
        return self.request(
            'GET', url, headers=headers, timeout=timeout, attempts=attempts, **kwargs)

    def head(self, url, headers=None, timeout=None, attempts=HttpClientBase.REQUEST_ATTEMPTS, **kwargs):
        """
        Head a url: the HEAD wrapper of request(), see it for the retry,
        the timeout, the extra arguments and the raised errors.

        A HEAD response carries no body: the status and the headers are the
        answer of the request (the probe of a path asks HEAD to learn whether
        the mirror serves it, see SyncHttpProbe.probe_function).

        Args:
            url (str): URL to head
            headers (dict, optional): Request headers
            timeout (float | httpx2.Timeout, optional): Request
                timeout, the default timeout of the class when not
                given, see request()
            attempts (int): Attempts of the request. Defaults to
                REQUEST_ATTEMPTS, a single-shot request passes 1
            **kwargs: Any other argument of httpx2.Client.head(), see
                request()

        Returns:
            httpx2.Response: The response

        Raises:
            httpx2.HTTPError: If the request fails
        """
        return self.request(
            'HEAD', url, headers=headers, timeout=timeout, attempts=attempts, **kwargs)

    def stream_once(self, url, consume, headers=None, timeout=None, **kwargs):
        """
        Send one streamed request attempt, without retry.

        A caller that owns the retry loop (for example a caller wrapping each
        attempt in its own concurrency limiter) calls this per attempt and
        passes the attempt to retry(). The status is classified exactly as
        stream().

        Args:
            url (str): URL to request
            consume (Callable[[httpx2.Response], Any]): Consumer of one
                attempt, called with the open response
            headers (dict, optional): Request headers
            timeout (float | httpx2.Timeout, optional): Request
                timeout, the default timeout of the class when not
                given, see request()
            **kwargs: Any other argument of httpx2.Client.stream()
        """
        timeout = self._get_timeout(timeout)
        client = self._get_client()
        with client.stream('GET', url, headers=headers, timeout=timeout, **kwargs) as response:
            self._raise_for_status(response)
            consume(response)

    def stream(self, url, consume, headers=None, timeout=None, attempts=HttpClientBase.REQUEST_ATTEMPTS,
               **kwargs):
        """
        Get a url and hand the streamed response to a consumer, retrying
        the whole transfer.

        The core of a download: the response body is not read into
        memory, the consumer reads it (e.g. response.iter_bytes() into
        an atomic file write). A transport error while opening the
        response and a transport error while the consumer reads it
        (e.g. a read timeout in the middle of a download) discard the
        attempt and the transfer is started over with a fresh request:
        the consumer is called once per attempt and must leave nothing
        of a failed attempt behind (an atomic write discards its tmp
        file on a failure). Any other failure of the consumer (e.g. a
        hash check of the bytes) is logged and raised as-is, it is never
        retried.

        Args:
            url (str): URL to get
            consume (Callable[[httpx2.Response], Any]): Consumer of one
                attempt, called with the open response of a fresh
                request; every byte it does not read is discarded with
                the attempt
            headers (dict, optional): Request headers
            timeout (float | httpx2.Timeout, optional): Request
                timeout, the default timeout of the class when not
                given, see request()
            attempts (int): Attempts of the transfer. Defaults to
                REQUEST_ATTEMPTS, a single-shot transfer passes 1
            **kwargs: Any other argument of httpx2.Client.stream(), see
                request()

        Raises:
            httpx2.HTTPError: If the transfer fails on every attempt:
                the transport error of the last one, or the status
                error of the server
            Exception: The failure of the consumer, raised as-is
        """
        timeout = self._get_timeout(timeout)

        def attempt():
            self.stream_once(url, consume, headers=headers, timeout=timeout, **kwargs)

        self.retry(url, attempt, attempts)
