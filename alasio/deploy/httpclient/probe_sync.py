"""
The blocking flavour of the mirror probes: the thread pool race (SyncProbe) and
its HTTP twin (SyncHttpProbe).

The twin of probe_async: the same flow (probe_base.ProbeBase documents it, the
async module implements it first), the same record and lock keys; the groups run
on the shared thread pool here, a blocking request cannot be cancelled from
outside, so the losing probes of a race finish in their own time and their
results are dropped (at most one probe timeout of extra traffic).

The sync flavour is the one of the synchronous tools of the deploy domain, e.g.
the wheel fetch of the pack server (see the module note of client_sync.py): the
backend and the deploy jobs run on the event loop and use probe_async.

httpx2 is imported lazily in the places that use it: the package resolves its
own version with importlib.metadata at import time, which the in-memory
filesystem of the tests cannot answer.
"""
import threading
from time import perf_counter

from alasio.deploy.httpclient.client_sync import HttpClient
from alasio.deploy.httpclient.probe_base import CandidateUnusable, ChainsExhausted, ProbeBase
from alasio.deploy.httpclient.probe_mirrors import AllMirrorsFailedError, RangeUnsupportedError
from alasio.ext.concurrent.threadpool import THREAD_POOL
from alasio.logger import logger
from alasio.logger.utils import stringify_event

# {(scene, name): threading.Lock}: the blocking twin of probe_async.probe_lock,
# the same keys and the same purpose (one probe per key in this process)
_probe_locks = {}
# guards the get-or-create of _probe_locks: two threads that find no lock for
# the same key at the same moment would otherwise create one lock each, and
# their probes would run beside each other
_create_lock = threading.Lock()


def probe_lock(scene, name):
    """
    The in-process lock of one (scene, name) key, the blocking twin of
    probe_async.probe_lock(): the lock itself, held with
    `with probe_lock(...):`.

    Two threads of the process may find no usable record at the same moment:
    the lock serializes their probes and the second one reads the record again
    after acquiring it (see SyncProbe.resolve).

    Args:
        scene (str): Usage domain of the candidate set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed

    Returns:
        threading.Lock: The lock of the key, not acquired yet
    """
    key = (scene, name)
    with _create_lock:
        lock = _probe_locks.get(key, None)
        if lock is None:
            lock = _probe_locks[key] = threading.Lock()
    return lock


class _Chains:
    """
    The shared state of one chains race of SyncProbe: the chain that served the
    path, the number of exhausted chains and the errors outside the failure
    types, guarded by a lock (the chains run on threads of the pool, unlike
    the tasks of the async engine which share one thread).
    """

    def __init__(self, chain_count):
        """
        Args:
            chain_count (int): Number of chains racing
        """
        self.chain_count = chain_count
        self.decided = threading.Event()
        self.lock = threading.Lock()
        self.winner = []
        self.errors = []
        self.exhausted = 0

    def win(self, name, payload):
        """
        Record the chain that served the path and decide the race.

        Args:
            name (str): Name of the winning candidate
            payload (Any): Payload of the winner
        """
        with self.lock:
            self.winner.append((name, payload))
            self.decided.set()

    def exhaust(self):
        """
        Count one exhausted chain and decide the race when every chain is
        exhausted.
        """
        with self.lock:
            self.exhausted += 1
            if self.exhausted == self.chain_count:
                self.decided.set()

    def error(self, exception):
        """
        Record a failure outside the failure types of the domain and decide the
        race.

        Args:
            exception (Exception): The bug of the flow
        """
        with self.lock:
            self.errors.append(exception)
            self.decided.set()


class SyncProbe(ProbeBase):
    """
    The blocking flavour of a mirror probe: the thread pool chains and the
    resolution flow (probe_base documents the flow, probe_async implements it
    first; this is the blocking twin, see the module note).

    Attributes:
        FAILURES (tuple): The failure types of the domain that mean "this
            mirror cannot serve the request", see AsyncProbe.
    """

    # failure types of the domain, e.g. (PackDecodeError,)
    FAILURES = ()

    def failures(self):
        """
        The failure types classified by this flavour: the HTTP failures of the
        deploy domain and the FAILURES of the domain, see AsyncProbe.failures().

        Returns:
            tuple[type, ...]: The exception types of a mirror failure
        """
        import httpx2
        return (httpx2.HTTPError, RangeUnsupportedError, *self.FAILURES)

    def fetch(self, path, work=None):
        """
        Serve one path: resolve the mirror, run the work of the flow on it,
        and fall back to the other candidates when the mirror cannot serve it,
        see AsyncProbe.fetch() for the semantics.

        Args:
            path (str): Path of the request
            work (Callable, optional): The blocking work of the flow on one
                mirror, `work(name, url)`. Defaults to None, the plain request
                of the flavour

        Returns:
            Any: The payload of the flow: the payload of the probe when it was
                the request itself, the payload of the work otherwise

        Raises:
            Exception: The failure of the work when no other candidate serves
                the path
            AllMirrorsFailedError: If the probe of a record-less instance finds
                no usable candidate, before any request of the flow had a
                chance to run
        """
        probed = self.was_probed(path)
        # the candidate probes that failed in this request, shared by the
        # selection race and the fallback, see _probe()
        probe_failures = {}
        name, payload = self.resolve(path, probe_failures)
        if payload is not None:
            # the probe was the request itself: its payload is the answer of
            # the flow, no request of its own is made
            return payload
        try:
            result = self.work(name, path, work)
        except self.failures() as e:
            failure = e
        else:
            # the mirror served the request: it becomes the selection of the
            # instance (a record that selected the mirror is committed already)
            self._commit(name)
            return result
        if self.mirrors.single or probed:
            # nothing to select from, or the path was probed by an earlier
            # request of this instance: the failure is the answer
            raise failure
        logger.warning(f'Mirror "{name}" is not usable: {stringify_event(failure)}')
        return self.fallback(name, path, work, failure, probe_failures)

    def fallback(self, failed, path, work, failure, probe_failures=None):
        """
        Serve the path on the candidates that are left after a mirror failed,
        the blocking twin of AsyncProbe.fallback(): one chain per group, the
        candidate that failed the work and the candidates whose probe already
        failed in this request are left out, the chains race through chains(),
        the candidate probe failures of the request are reused from
        probe_failures (see fetch()). A candidate whose work fails is logged
        with its failure (stringify_event), like a failed probe. The chain
        that serves the path wins and its mirror is committed as the selection
        of the instance (see _commit()). When no candidate is left, or every
        chain fails, the failure that triggered the fallback is the answer of
        the path. The outcome is always logged: success logs
        `Mirror "x" served "{path}"` and the [Mirror] of _commit(), a total
        failure logs `Failed to fetch ...: no mirror is usable`, and a bug of
        the flow logs `Failed to fetch ...: <stringify_event(e)>` and
        propagates as-is.

        Args:
            failed (str): Mirror the work failed on, left out of the chains
            path (str): Path of the request
            work (Callable, optional): The blocking work of the flow on one
                mirror, `work(name, url)`
            failure (Exception): Failure of the resolved mirror, the answer
                of the path when every chain fails
            probe_failures (dict, optional): Failures of the candidate probes
                of the request, see fetch(). Defaults to None, a table of the
                fallback itself

        Returns:
            Any: The payload of the chain that served the path

        Raises:
            Exception: The failure of the resolved mirror when every chain
                fails
        """
        probe_failures = {} if probe_failures is None else probe_failures
        self.mark_probed(path)
        chains = [
            [
                name
                for name in members
                if name != failed and name not in probe_failures
            ]
            for members in self.mirrors.groups.values()
        ]
        chains = [chain for chain in chains if chain]
        if not chains:
            logger.error(f'Failed to fetch {self.key} for "{path}": no mirror is usable')
            raise failure
        names = [name for chain in chains for name in chain]
        logger.info(
            f'Probing {self.key} for "{path}" without "{failed}": {", ".join(names)}')

        def serve(name):
            payload = self._probe(name, path, probe_failures)
            if payload is not None:
                return payload
            try:
                return self.work(name, path, work)
            except self.failures() as e:
                logger.warning(f'Mirror "{name}" is not usable: {stringify_event(e)}')
                raise CandidateUnusable(e) from e

        try:
            name, payload = self.chains(chains, serve)
        except ChainsExhausted:
            # every alternative failed: the failure that triggered the
            # fallback is the answer of the path, the outcome is logged
            logger.error(f'Failed to fetch {self.key} for "{path}": no mirror is usable')
            raise failure from None
        except Exception as e:
            # a bug of the flow: the outcome is logged, the error propagates
            logger.error(f'Failed to fetch {self.key} for "{path}": {stringify_event(e)}')
            raise
        logger.info(f'Mirror "{name}" served "{path}"')
        self._commit(name)
        return payload

    def chains(self, chains, serve):
        """
        Race the chains of candidates of one request on the shared thread
        pool, see AsyncProbe.chains() for the semantics. A blocking attempt
        cannot be cancelled from outside: a losing chain stops before its next
        member and its in-flight request finishes in its own time, the result
        is dropped.

        Args:
            chains (list[list[str]]): Candidate names per chain, in the
                declared order
            serve (Callable): `serve(name)` -> payload, raises
                CandidateUnusable when the candidate cannot serve the path

        Returns:
            tuple[str, Any]: Name and payload of the first candidate that
                served the path

        Raises:
            ChainsExhausted: If every chain is exhausted
        """
        state = _Chains(len(chains))
        for chain in chains:
            THREAD_POOL.start_thread_soon(self._chain, chain, serve, state)
        state.decided.wait()
        if state.errors:
            raise state.errors[0]
        if not state.winner:
            raise ChainsExhausted()
        return state.winner[0]

    def _chain(self, chain, serve, state):
        """
        Try the members of one chain in the declared order, the thread body of
        chains().

        Args:
            chain (list[str]): Candidate names of the chain
            serve (Callable): The attempt of one candidate, see chains()
            state (_Chains): Shared state of the race
        """
        try:
            for name in chain:
                if state.decided.is_set():
                    # another chain served the path (or failed with a bug):
                    # the remaining members of this chain are not tried
                    return
                try:
                    payload = serve(name)
                except CandidateUnusable:
                    continue
                state.win(name, payload)
                return
            state.exhaust()
        except Exception as e:
            # a failure outside the failure types of the domain is a bug of
            # the flow, not an answer of the candidate: it is raised as-is
            state.error(e)

    def work(self, name, path, work=None):
        """
        Run the work of a flow on one mirror: the caller's own, or the plain
        request of the flavour, see AsyncProbe.work().

        Args:
            name (str): Mirror name to work on
            path (str): Path of the request
            work (Callable, optional): `work(name, url)`. Defaults to None, the
                plain request of the flavour

        Returns:
            Any: The payload of the work
        """
        if work is None:
            return self.request(name, self.mirrors.url_of(name), path)
        return work(name, self.mirrors.url_of(name))

    def _probe(self, name, path, probe_failures):
        """
        Probe one candidate for one path, once per request, the blocking twin
        of AsyncProbe._probe().

        Args:
            name (str): Candidate name to probe
            path (str): Path of the request
            probe_failures (dict): {name: failure} of the probes that failed
                in this request

        Returns:
            Any: The payload of probe_function()

        Raises:
            CandidateUnusable: The candidate cannot serve the path, the chain
                moves on to its next member
        """
        failure = probe_failures.get(name)
        if failure is not None:
            raise CandidateUnusable(failure)
        start = perf_counter()
        try:
            payload = self.probe_function(name, self.mirrors.url_of(name), path)
        except Exception as e:
            # one candidate must never hang the probe: every failure makes it
            # unusable and the chain moves on
            logger.warning(f'Mirror "{name}" is not usable: {stringify_event(e)}')
            probe_failures[name] = e
            raise CandidateUnusable(e) from e
        logger.info(f'Mirror "{name}" responded in {(perf_counter() - start) * 1000:.0f}ms')
        return payload

    def _commit(self, name):
        """
        Commit the mirror that served the request: record it for the machine,
        make it the mirror of this instance and log it as the selection, the
        blocking twin of AsyncProbe._commit().

        Args:
            name (str): Name of the mirror that served the request
        """
        if self._mirror == name:
            return
        self.save_record(name)
        self._mirror = name
        logger.attr(f'Mirror {self.key}', name)

    def resolve(self, path, probe_failures=None):
        """
        Resolve the mirror of this instance for one path, probing only when
        needed, see AsyncProbe.resolve() for the semantics.

        Args:
            path (str): Path of the first request of the flow
            probe_failures (dict, optional): Failures of the candidate probes
                of the request, see fetch(); the selection race fills the
                failures the fallback of the request reuses

        Returns:
            tuple[str, Any]: The mirror name, and the payload of the probe
                (None when it fetched nothing)

        Raises:
            AllMirrorsFailedError: If no candidate of any group is usable
        """
        if self._mirror:
            return self._mirror, None
        single = self.mirrors.single
        if single:
            self._mirror = single
            return single, None
        name = self.load_record()
        if name:
            self._mirror = name
            return name, None
        with probe_lock(self.SCENE, self.name):
            # another thread may have probed the key while this one waited
            name = self.load_record()
            if name:
                self._mirror = name
                return name, None
            return self.probe(path, probe_failures)

    def probe(self, path, probe_failures=None):
        """
        Probe one path: race the chains of the candidates, commit the winner
        when the probe was the request itself and mark the path probed, see
        AsyncProbe.probe().

        Args:
            path (str): Path of the request to probe
            probe_failures (dict, optional): Failures of the candidate probes
                of the request, see fetch()

        Returns:
            tuple[str, Any]: Name and payload of the winner

        Raises:
            AllMirrorsFailedError: If no candidate of any group is usable
        """
        self.mark_probed(path)
        name, payload = self.run(path, probe_failures)
        if payload is not None:
            # the probe was the request itself: the winner served the request
            # and is the selection of the instance (this runs under the probe
            # lock inside resolve())
            self._commit(name)
        return name, payload

    def run(self, path, probe_failures=None):
        """
        Race the candidates of every group for one path on the shared thread
        pool and return the first usable one, see AsyncProbe.run() for the
        semantics. The losing chains are not cancelled (a blocking request
        cannot be interrupted from outside): they stop before their next member
        and the in-flight request finishes in its own time.

        Args:
            path (str): Path of the request the candidates are probed for
            probe_failures (dict, optional): Failures of the candidate probes
                of the request, see fetch(). Defaults to None, a table of the
                race itself

        Returns:
            tuple[str, Any]: Name and payload of the winner

        Raises:
            AllMirrorsFailedError: If no candidate of any group is usable, the
                message carries every failure; the failure is logged with an
                ERROR too (the caller may swallow the exception, see fetch())
        """
        probe_failures = {} if probe_failures is None else probe_failures
        chains = [[*members] for members in self.mirrors.groups.values()]
        names = [name for chain in chains for name in chain]
        logger.info(f'Probing {self.key} for "{path}": {", ".join(names)}')

        def serve(name):
            return self._probe(name, path, probe_failures)

        try:
            name, payload = self.chains(chains, serve)
        except ChainsExhausted:
            # no candidate of any group is usable: the per-candidate warnings
            # above carry the reasons, this line marks the failed probe (the
            # caller may swallow the exception, see fetch())
            logger.error(f'Failed to probe {self.key} for "{path}": no mirror is usable')
            reasons = [
                f'{name}: {stringify_event(probe_failures[name])}'
                for chain in chains for name in chain
            ]
            raise AllMirrorsFailedError('; '.join(reasons)) from None
        return name, payload


class SyncHttpProbe(SyncProbe):
    """
    The probe of the HTTP domains for synchronous callers: the blocking twin of
    AsyncHttpProbe, over HttpClient (see its module note for the tools of the
    sync side, e.g. the pack server).
    """

    # the status codes that mean the server does not support the HEAD method
    # (405 Method Not Allowed / 501 Not Implemented): the candidate is probed
    # with a one-byte range GET instead, see head()
    HEAD_UNSUPPORTED = (405, 501)

    def __init__(self, mirrors, name='', client=None):
        """
        Args:
            mirrors (Mirrors | str | dict): The candidate structure, see
                Mirrors.from_input() for the accepted forms
            name (str): Identity of this candidate set inside its scene.
                Defaults to ''
            client (httpx2.Client | HttpClient, optional): Client to send the
                requests with, or an HttpClient whose client is taken. Its
                lifetime belongs to the caller (this class never closes an
                injected client). Defaults to None, a client of this instance is
                created on the first request and close() closes it
        """
        super().__init__(mirrors, name=name)
        self._http = HttpClient(client)

    def close(self):
        """
        Close the http client of this instance when it created one, see
        HttpClient.close(). An injected client is never closed.
        """
        self._http.close()

    def probe_function(self, name, url, path):
        """
        Probe one candidate for one path: a HEAD, see
        AsyncHttpProbe.probe_function().

        Args:
            name (str): Candidate name, for the logs and the errors
            url (str): Base url of the candidate
            path (str): Path of the request to probe

        Returns:
            None: The probe fetched nothing, the flow requests the path itself

        Raises:
            httpx2.HTTPError: If the candidate does not answer 2xx
        """
        self.head(url, path)
        return None

    def request(self, name, url, path):
        """
        Make the plain request of a flow on one mirror: GET the path, see
        AsyncHttpProbe.request().

        Args:
            name (str): Mirror name the request goes to, for the logs
            url (str): Base url of that mirror
            path (str): Path of the request

        Returns:
            bytes: The body of the response

        Raises:
            httpx2.HTTPError: If the request fails
        """
        return self.get_bytes(url, path)

    def head(self, url, path, headers=None):
        """
        HEAD a path of one mirror: the default probe request of a path, see
        AsyncHttpProbe.head() for the semantics and the status codes.

        A server that does not support the HEAD method (405 / 501) is probed
        with a one-byte range GET instead: the status of that answer is the
        availability of the path, and its body is never read (see _drop_body).

        Args:
            url (str): Base url of the mirror
            path (str): Path of the request to probe
            headers (dict, optional): Request headers

        Raises:
            httpx2.HTTPError: If the mirror does not serve the path
        """
        import httpx2
        try:
            self._http.head(
                f'{url}{path}', headers=headers, timeout=HttpClient.PROBE_TIMEOUT)
            return
        except httpx2.HTTPStatusError as e:
            if e.response.status_code not in self.HEAD_UNSUPPORTED:
                raise
        # the server does not support HEAD (405 / 501): a one-byte range GET is
        # the smallest real request, its status is the availability. The request
        # runs outside the except block: the block keeps the handling of the
        # status error only
        self._http.stream(
            f'{url}{path}', self._drop_body,
            headers={**(headers or {}), 'Range': 'bytes=0-0'},
            timeout=HttpClient.PROBE_TIMEOUT)

    @staticmethod
    def _drop_body(response):
        """
        The consumer of a probe that reads no body: the status of the response
        is the whole answer (the client classified it before the consumer), the
        transfer is dropped with the open response.

        Args:
            response (httpx2.Response): The open response to drop
        """

    def get_bytes(self, url, path, headers=None, timeout=None):
        """
        Get the body of one path on one mirror: the real request of a flow,
        see AsyncHttpProbe.get_bytes() for the semantics (a 200 of a request
        carrying a Range header raises RangeUnsupportedError before the body
        is read).

        Args:
            url (str): Base url of the mirror
            path (str): Path of the request
            headers (dict, optional): Request headers, e.g. the range
            timeout (float | httpx2.Timeout, optional): Request timeout, the
                default timeout of the http client when not given

        Returns:
            bytes: The body of the response

        Raises:
            httpx2.HTTPError: If the request fails
            RangeUnsupportedError: If the mirror ignored a range request
        """
        collected = []

        def consume(response):
            if headers is not None and 'Range' in headers and response.status_code == 200:
                # a request that carries a Range header must be answered with
                # the range: a 200 means the server ignored it
                raise RangeUnsupportedError(
                    f'The mirror does not support range requests: {response.url}')
            # the buffer is local until the transfer completes: a failed
            # attempt must leave nothing behind for the retry
            chunks = list(response.iter_bytes())
            collected.clear()
            collected.extend(chunks)

        self._http.stream(f'{url}{path}', consume, headers=headers, timeout=timeout)
        return b''.join(collected)
