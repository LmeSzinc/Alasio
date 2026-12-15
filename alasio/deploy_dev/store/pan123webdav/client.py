"""
The HTTP clients of the 123pan APIs: the shared AsyncHttpClient with the
protocol answers of the service.

AsyncHttpClient owns the retry loop, the retry policy (retry_errors(),
REQUEST_ATTEMPTS, RETRY_BACKOFF), the shared client options and the log of
every failed attempt. WebDavHttpClient only declares what a WebDAV answer of
123pan means to the retry loop:

- a redirect is a normal answer of the WebDAV origin (GET of a file answers
  302 to the signed CDN address) and is returned as a response;
- a status another attempt may fix (408 timeout, 423 locked, 429 throttle and
  5xx) raises RetryableStatusError, which retry_errors() declares, so the
  retry loop of AsyncHttpClient retries it; any other non-2xx answer raises
  HTTPStatusError as in the base class and is never retried;
- the sustained-rate throttle of 123pan is not an answer: over the limit the
  server delays the request without a 429 or a Retry-After, so the retry loop
  never sees it (see the rate limit notes of the API methods in api.py).

CdnHttpClient extends the same policy to the direct-link API: 403 is returned
to the caller instead of raised, because its JSON body is the only way to tell
an unavailable object (code 1023) from another refusal.
"""

import httpx2

from alasio.deploy.httpclient.client_async import AsyncHttpClient

# statuses another attempt may fix: timeout, locked, quota/throttle and the
# server side failures. A 4xx other than these is the answer of the server and
# is raised at once. The attempts and the wait between them are the shared
# policy of AsyncHttpClient (REQUEST_ATTEMPTS, RETRY_BACKOFF). 123pan does not
# signal its own sustained-rate throttle with 429 or Retry-After (it only
# delays the answer), so 429 stays here for a server that answers it directly.
RETRY_STATUSES = frozenset((408, 423, 429, 500, 502, 503, 504))


class RetryableStatusError(httpx2.HTTPStatusError):
    """
    A status answer another attempt may fix (408, 423, 429 or 5xx).
    """


class WebDavHttpClient(AsyncHttpClient):
    """
    The client of the API: the shared async client with the WebDAV handling of
    123pan.
    """

    @classmethod
    def retry_errors(cls):
        """
        The failures of one attempt that another attempt may fix: the transport
        errors of AsyncHttpClient, and the retryable statuses of 123pan
        (RETRY_STATUSES) raised as RetryableStatusError by _raise_for_status().

        Returns:
            tuple[type[BaseException], ...]: The types retried
        """
        return AsyncHttpClient.retry_errors() + (RetryableStatusError,)

    def _raise_for_status(self, response):
        """
        Classify one answer: a redirect passes, a retryable status raises the
        retryable subclass, any other non-2xx answer raises the status error of
        the base class.

        Args:
            response (httpx2.Response): Response of one attempt

        Raises:
            httpx2.HTTPStatusError: If the response is 4xx or 5xx
        """
        status = response.status_code
        if 300 <= status < 400:
            return
        try:
            super()._raise_for_status(response)
        except httpx2.HTTPStatusError as e:
            if status not in RETRY_STATUSES:
                raise
            raise RetryableStatusError(str(e), request=e.request, response=e.response) from None


class CdnHttpClient(WebDavHttpClient):
    """
    The client of the direct-link API: the WebDAV policy with a 403 returned
    to the caller.

    The direct link answers a missing or unavailable object with 403 and a JSON
    body carrying code 1023; the API has to read that body to tell it from
    another 403. Every other status is classified as WebDavHttpClient does.
    """

    def _raise_for_status(self, response):
        """
        Return a 403 to the caller for its body; classify every other answer
        with the WebDAV policy.

        Args:
            response (httpx2.Response): Response of one attempt

        Raises:
            httpx2.HTTPStatusError: If the response is a refused or failed
                status other than 403
        """
        if response.status_code == 403:
            return
        super()._raise_for_status(response)
