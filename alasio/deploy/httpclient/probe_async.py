"""
The async flavour of the mirror probes: the trio race (AsyncProbe) and its HTTP
twin (AsyncHttpProbe).

The flow is documented by probe_base.ProbeBase, the identity of a probe
(mirrors, name, SCENE) and the record calls are shared; this module owns the
concurrency (a trio nursery per probe), the probe lock of the process
(probe_lock) and the HTTP transfer of the deploy domain.

The async flavour is the one of the trio callers: the backend update checks and
the deploy jobs (ServerFile, PypiFile). A cancelled task interrupts an in-flight
request, the local phases of a flow are awaited on the event loop of the caller.

httpx2 is imported lazily in the places that use it: the package resolves its
own version with importlib.metadata at import time, which the in-memory
filesystem of the tests cannot answer.
"""
import threading
from time import perf_counter

import trio

from alasio.deploy.httpclient.client_async import AsyncHttpClient
from alasio.deploy.httpclient.probe_base import CandidateUnusable, ChainsExhausted, ProbeBase
from alasio.deploy.httpclient.probe_mirrors import AllMirrorsFailedError, RangeUnsupportedError
from alasio.logger import logger
from alasio.logger.utils import stringify_event

# {(scene, name): trio.Lock}: the probe of one candidate set runs at most once
# at a time inside this process. The keys are bounded by the scenes times the
# set names of the process (tens of an installation), the locks live for the
# life of the process and are never collected.
_probe_locks = {}
# guards the get-or-create of _probe_locks: two flows that find no lock for the
# same key at the same moment would otherwise create one lock each, and their
# probes would run beside each other. A plain threading lock on purpose: it is
# held for the two dict operations only, never while probing, and the caller
# needs the lock synchronously (it acquires it with `async with`)
_create_lock = threading.Lock()


def probe_lock(scene, name):
    """
    The in-process lock of one (scene, name) key: the lock itself, held with
    `async with probe_lock(...):`.

    Two flows of the process (two mods, a check and an update, a dep channel of
    the same mod) may find no usable record at the same moment. The lock
    serializes their probes, and the second one reads the record again after
    acquiring it: exactly one probe per key runs, the other flow reuses the
    winner it wrote (see AsyncProbe.resolve). It only guards the probe of the
    key (a few seconds of network IO), never the whole flow: the resolved
    mirror is cached by the instance afterwards, the requests of a flow do not
    take the lock.

    The lock is per process on purpose: the record is a hint and the worst case
    of two processes probing at once is a few extra requests, a database lock
    would guard nothing (see probe_db).

    Args:
        scene (str): Usage domain of the candidate set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed

    Returns:
        trio.Lock: The lock of the key, not acquired yet
    """
    key = (scene, name)
    with _create_lock:
        lock = _probe_locks.get(key, None)
        if lock is None:
            lock = _probe_locks[key] = trio.Lock()
    return lock


class AsyncProbe(ProbeBase):
    """
    The async flavour of a mirror probe: the trio race and the resolution flow
    (probe_base documents the flow, this class implements it).

    Attributes:
        FAILURES (tuple): The failure types of the domain that mean "this
            mirror cannot serve the request". The flavour adds the HTTP
            failures on top (failures()); Exception is never added on purpose,
            a coding error (KeyError, ...) must propagate instead of being read
            as a failure of the mirror.
    """

    # failure types of the domain, e.g. ServerFile.FAILURES = (PackDecodeError,)
    FAILURES = ()

    def failures(self):
        """
        The failure types classified by this flavour: the HTTP failures of the
        deploy domain and the FAILURES of the domain.

        A failure of one of them leaves the mirror out of the path and falls
        back to the remaining candidates (see AsyncProbe.fetch()); every other
        exception (a coding error) propagates as-is.

        Returns:
            tuple[type, ...]: The exception types of a mirror failure
        """
        import httpx2
        return (httpx2.HTTPError, RangeUnsupportedError, *self.FAILURES)

    async def fetch(self, path, work=None):
        """
        Serve one path: resolve the mirror, run the work of the flow on it,
        and fall back to the other candidates when the mirror cannot serve it.

        The resolved mirror (the record of the machine, the only mirror of a
        single mirror set, or the winner of the selection race of the path)
        runs the work of the flow: the caller's own, or the plain request of
        the flavour. The payload of the probe is the answer of the flow when
        the probe was the request itself (a small path, see probe_function):
        the probe fetched and validated it, the flow consumes it and makes no
        request of its own.

        The mirror of the instance and the record are committed when a mirror
        serves the request (see _commit()): a probe that was the request itself
        commits its winner inside probe(), the work of a selection winner
        commits it when the work succeeds, and the fallback commits the
        candidate that finally served the path. A candidate whose work fails is
        not committed and nothing is logged for it as the selection: the
        [Mirror] log and the record always name a mirror that served a request.
        A failed work is logged with its failure (stringify_event), like a
        failed probe.

        A work that fails with one of the failure types of the domain leaves
        the mirror out of the path and falls back to the remaining candidates
        (see fallback()): the selection race and the fallback are two
        applications of one engine (chains()), and they share the candidate
        probe failures of the request (probe_failures), so a candidate the
        selection race probed and failed is not probed again by the fallback
        and not offered to it as a candidate.

        A path probed or fallen back on by an earlier request of this instance
        is not tried again: the failure of the work is the answer (one probe
        and one fallback per path per instance).

        Args:
            path (str): Path of the request
            work (Callable, optional): The async work of the flow on one
                mirror, `await work(name, url)`. Defaults to None, the plain
                request of the flavour (request()); a flow that needs more than
                it (the ranges of the index pack, the validation of a file
                record) passes its own work, so the fallback covers it too
                (see ServerFile.get_index_pack).

        Returns:
            Any: The payload of the flow: the payload of the probe when it was
                the request itself, the payload of the work otherwise

        Raises:
            Exception: The failure of the work when no other candidate
                serves the path
            AllMirrorsFailedError: If the probe of a record-less instance finds
                no usable candidate, before any request of the flow had a
                chance to run
        """
        # whether an earlier request of this instance probed the path: such a
        # request already tried every candidate, the failure below is the
        # answer
        probed = self.was_probed(path)
        # the candidate probes that failed in this request, shared by the
        # selection race and the fallback, see _probe()
        probe_failures = {}
        name, payload = await self.resolve(path, probe_failures)
        if payload is not None:
            # the probe was the request itself: its payload is the answer of
            # the flow, no request of its own is made
            return payload
        try:
            result = await self.work(name, path, work)
        except self.failures() as e:
            failure = e
        else:
            # the mirror served the request: it becomes the selection of the
            # instance (a record that selected the mirror is committed already)
            await self._commit(name)
            return result
        if self.mirrors.single or probed:
            # nothing to select from, or the path was probed by an earlier
            # request of this instance: the failure is the answer
            raise failure
        logger.warning(f'Mirror "{name}" is not usable: {stringify_event(failure)}')
        return await self.fallback(name, path, work, failure, probe_failures)

    async def fallback(self, failed, path, work, failure, probe_failures=None):
        """
        Serve the path on the candidates that are left after a mirror failed.

        The remaining candidates are split into one chain per group, in the
        declaration order of the groups and of their members; the candidate that
        failed the work and the candidates whose probe already failed in this
        request (probe_failures) are left out: a candidate known unusable is
        not offered again, and when no candidate is left the failure that
        triggered the fallback is raised without probing anything. The chains
        race through chains(): a candidate is probed once (probe_function) and
        then worked on. A candidate whose work fails is logged with its failure
        (stringify_event), like a failed probe. The first chain that serves the
        path wins and cancels the other chains, and its mirror is named in the
        log as the one that served the path and committed as the selection of
        the instance (see _commit()). When every chain fails, the failure that
        triggered the fallback (the work failure of the resolved mirror) is the
        answer of the path. The outcome is always logged: success logs
        `Mirror "x" served "{path}"` and the [Mirror] of _commit(), a total
        failure logs `Failed to fetch ...: no mirror is usable`, and a bug of
        the flow logs `Failed to fetch ...: <stringify_event(e)>` and
        propagates as-is.

        Args:
            failed (str): Mirror the work failed on, left out of the chains
            path (str): Path of the request
            work (Callable, optional): The async work of the flow on one
                mirror, `await work(name, url)`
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
        # a path is fallen back on once per instance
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

        async def serve(name):
            payload = await self._probe(name, path, probe_failures)
            if payload is not None:
                return payload
            try:
                return await self.work(name, path, work)
            except self.failures() as e:
                logger.warning(f'Mirror "{name}" is not usable: {stringify_event(e)}')
                raise CandidateUnusable(e) from e

        try:
            name, payload = await self.chains(chains, serve)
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
        await self._commit(name)
        return payload

    async def chains(self, chains, serve):
        """
        Race the chains of candidates of one request: one chain per group, the
        chains run at once (a trio task per chain), the members of a chain are
        tried in the declared order.

        serve(name) is the attempt of one candidate: it returns the payload of
        the candidate, or raises CandidateUnusable and the chain moves on to
        its next member. Any other exception is a bug of the flow, not an
        answer of the candidate: it cancels the other chains and is raised
        as-is.

        The first candidate that yields a payload wins and the other chains are
        cancelled, they do not run to their timeouts. When every chain is
        exhausted, ChainsExhausted signals it: the engine carries no failure
        records, the caller knows the outcomes of its serve() itself (the
        selection race summarizes the probe_failures table of the request, the
        fallback keeps the failure that triggered it).

        The engine is the one of the selection race (run()) and of the fallback
        (fallback()): the difference between the two is the serve() they pass.

        Args:
            chains (list[list[str]]): Candidate names per chain, in the
                declared order
            serve (Callable): `await serve(name)` -> payload, raises
                CandidateUnusable when the candidate cannot serve the path

        Returns:
            tuple[str, Any]: Name and payload of the first candidate that
                served the path

        Raises:
            ChainsExhausted: If every chain is exhausted
        """
        winner = []
        exhausted = 0
        errors = []
        decided = trio.Event()

        async def run_chain(chain):
            nonlocal exhausted
            for name in chain:
                try:
                    payload = await serve(name)
                except CandidateUnusable:
                    continue
                winner.append((name, payload))
                decided.set()
                return
            exhausted += 1
            if exhausted == len(chains):
                decided.set()

        async def guard(chain):
            # a failure outside the failure types of the domain is a bug of
            # the flow, not an answer of the candidate: it is raised as-is
            try:
                await run_chain(chain)
            except Exception as e:
                errors.append(e)
                decided.set()

        async with trio.open_nursery() as nursery:
            for chain in chains:
                nursery.start_soon(guard, chain)
            await decided.wait()
            nursery.cancel_scope.cancel()
        if errors:
            raise errors[0]
        if not winner:
            raise ChainsExhausted()
        return winner[0]

    async def work(self, name, path, work=None):
        """
        Run the work of a flow on one mirror: the caller's own, or the plain
        request of the flavour.

        Args:
            name (str): Mirror name to work on
            path (str): Path of the request
            work (Callable, optional): `await work(name, url)`. Defaults to
                None, the plain request of the flavour (request())

        Returns:
            Any: The payload of the work
        """
        if work is None:
            return await self.request(name, self.mirrors.url_of(name), path)
        return await work(name, self.mirrors.url_of(name))

    async def _probe(self, name, path, probe_failures):
        """
        Probe one candidate for one path, once per request.

        A candidate whose probe failed earlier in this request is not probed
        again: the failure is kept in probe_failures, the table of the request
        shared by the selection race and the fallback. A failed probe is
        logged once, when it happens.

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
            payload = await self.probe_function(name, self.mirrors.url_of(name), path)
        except Exception as e:
            # one candidate must never hang the probe: every failure (http
            # error, malformed payload, anything a broken candidate raises)
            # makes it unusable and the chain moves on. trio.Cancelled is a
            # BaseException, it is never caught here and always propagates
            logger.warning(f'Mirror "{name}" is not usable: {stringify_event(e)}')
            probe_failures[name] = e
            raise CandidateUnusable(e) from e
        logger.info(f'Mirror "{name}" responded in {(perf_counter() - start) * 1000:.0f}ms')
        return payload

    async def _commit(self, name):
        """
        Commit the mirror that served the request: record it for the machine,
        make it the mirror of this instance and log it as the selection.

        A mirror the instance already resolved (a record hit or a single mirror
        set) is committed already: nothing is written and nothing is logged. A
        selection winner is committed only when it served the request (the
        probe was the request, or the work of the flow succeeded on it).

        Args:
            name (str): Name of the mirror that served the request
        """
        if self._mirror == name:
            return
        await trio.to_thread.run_sync(self.save_record, name)
        self._mirror = name
        logger.attr(f'Mirror {self.key}', name)

    async def resolve(self, path, probe_failures=None):
        """
        Resolve the mirror of this instance for one path, probing only when
        needed.

        The order: the mirror already resolved by this instance, the only
        mirror of a single mirror set (no selection to make, the record is
        skipped), the record of the machine (probe_db), and only then the
        selection race of the path (probe()). The race runs under probe_lock
        (one probe per key in this process) and reads the record again inside
        the lock: a flow that waited for the lock reuses the winner the other
        one just recorded. The winner is recorded and every later request of
        the instance goes to it (optimistic reuse), see the docstring of the
        class.

        Args:
            path (str): Path of the first request of the flow; the probe
                proves that a candidate can serve it
            probe_failures (dict, optional): Failures of the candidate probes
                of the request, see fetch(); the selection race fills the
                failures the fallback of the request reuses

        Returns:
            tuple[str, Any]: The mirror name, and the payload of the probe
                (None when it fetched nothing, see probe_function)

        Raises:
            AllMirrorsFailedError: If no candidate of any group is usable
        """
        if self._mirror:
            return self._mirror, None
        single = self.mirrors.single
        if single:
            # a single mirror set has nothing to select, and no record to read
            self._mirror = single
            return single, None
        name = await trio.to_thread.run_sync(self.load_record)
        if name:
            self._mirror = name
            return name, None
        async with probe_lock(self.SCENE, self.name):
            # another flow of the process may have probed the key while this
            # one waited for the lock: the record it wrote is the answer
            name = await trio.to_thread.run_sync(self.load_record)
            if name:
                self._mirror = name
                return name, None
            return await self.probe(path, probe_failures)

    async def probe(self, path, probe_failures=None):
        """
        Probe one path: race the chains of the candidates, commit the winner
        when the probe was the request itself and mark the path probed (one
        probe per path per instance).

        The caller brings the path to the race: the candidates are probed with
        it (the real request for a small path, its HEAD otherwise, see
        probe_function), so a mirror is only selected when it can serve what
        the flow needs.

        A probe that fetched nothing (a HEAD) only selects a candidate: the
        winner is committed by fetch() once the work of the flow succeeds on it
        (see _commit()), a winner whose work fails is not recorded.

        Args:
            path (str): Path of the request to probe
            probe_failures (dict, optional): Failures of the candidate probes
                of the request, see fetch()

        Returns:
            tuple[str, Any]: Name and payload of the winner; the payload is
                what probe_function() returned (None for a HEAD probe)

        Raises:
            AllMirrorsFailedError: If no candidate of any group is usable
        """
        self.mark_probed(path)
        name, payload = await self.run(path, probe_failures)
        if payload is not None:
            # the probe was the request itself: the winner served the request
            # and is the selection of the instance (this runs under the probe
            # lock inside resolve())
            await self._commit(name)
        return name, payload

    async def run(self, path, probe_failures=None):
        """
        Race the candidates of every group for one path and return the first
        usable one: the selection phase of a request, an application of
        chains() whose attempt of a candidate is its probe (see _probe()).

        Groups are connectivity paths and run in parallel (one chain per
        group): the earliest group with a usable member wins, the fastest
        reachable path is selected. The members of a group are probed in their
        declared order, the first usable one wins: the order is a preference
        (e.g. a free mirror before a metered one), a failed member falls
        through to the next one. Losing chains are cancelled as soon as a
        winner is found, instead of running to their timeouts.

        The failures of the probes are kept in probe_failures, the table of the
        request shared with the fallback (see fetch()): a candidate probed
        here is not probed again when the winner's work fails and the fallback
        of the request runs.

        The race selects a candidate only: nothing is committed or logged as
        the [Mirror] of the set here. The probe itself commits the winner when
        the probe was the request (probe()), fetch() commits it when the work
        of the flow succeeds on it (see _commit()).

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

        async def serve(name):
            return await self._probe(name, path, probe_failures)

        try:
            name, payload = await self.chains(chains, serve)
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


class AsyncHttpProbe(AsyncProbe):
    """
    The probe of the HTTP domains (pack, pypi): the HTTP probe request of a
    path and the transfer helpers of a flow.

    The default probe of a path is a HEAD: a HEAD learns whether the mirror
    serves the path without transferring it, the flow makes its own request
    afterwards and the validation of the content stays in the domain. A domain
    whose path is short and whose content decides whether the mirror is usable
    at all overrides probe_function() and returns the fetched payload, so the
    flow consumes it instead of requesting the path again (ServerFile and its
    latest.pack).

    The client of the instance is the injected AsyncHttpClient, or one created
    on the first request and reused by every later one; aclose() closes a
    client the instance created, an injected one belongs to the caller.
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
            name (str): Identity of this candidate set inside its scene,
                Defaults to ''
            client (httpx2.AsyncClient | AsyncHttpClient, optional): Client to
                send the requests with, or an AsyncHttpClient whose client is
                taken (see AsyncHttpClient). Its lifetime belongs to the caller
                (this class never closes an injected client). Defaults to None,
                a client of this instance is created on the first request and
                aclose() closes it
        """
        super().__init__(mirrors, name=name)
        # the retrying http client of this instance: the injected http client
        # wrapped, or one that creates its own on the first request
        self._http = AsyncHttpClient(client)

    async def aclose(self):
        """
        Close the http client of this instance when it created one, see
        AsyncHttpClient.aclose(). An injected client is never closed.
        """
        await self._http.aclose()

    async def probe_function(self, name, url, path):
        """
        Probe one candidate for one path: a HEAD.

        The probe answers whether the candidate serves the path (a 2xx, see
        head()) and fetches nothing: its payload is None and the flow requests
        the path itself. A domain whose path is short and must be validated on
        the spot overrides this method, fetches the path and returns its
        payload (ServerFile and its latest.pack), which the flow consumes
        instead of requesting the path again.

        Args:
            name (str): Candidate name, for the logs and the errors
            url (str): Base url of the candidate
            path (str): Path of the request to probe

        Returns:
            None: The probe fetched nothing, the flow requests the path itself

        Raises:
            httpx2.HTTPError: If the candidate does not answer 2xx
        """
        await self.head(url, path)
        return None

    async def request(self, name, url, path):
        """
        Make the plain request of a flow on one mirror: GET the path.

        The default work of the HTTP flavours, used by a flow that passes no
        work of its own (see AsyncProbe.fetch): the bytes of the path. A flow
        that needs more (a range, a parse, a validation) passes its own work.

        Args:
            name (str): Mirror name the request goes to, for the logs
            url (str): Base url of that mirror
            path (str): Path of the request

        Returns:
            bytes: The body of the response

        Raises:
            httpx2.HTTPError: If the request fails
        """
        return await self.get_bytes(url, path)

    async def head(self, url, path, headers=None):
        """
        HEAD a path of one mirror: the default probe request of a path.

        The status of the answer decides: a 2xx means the candidate serves the
        path, any other status means it does not (the status error is raised,
        the race moves on to the next candidate). A server that does not
        support the HEAD method (405 / 501) is probed with a one-byte range GET
        instead: the status of that answer is the availability of the path, and
        its body is never read (a server that ignores the range would otherwise
        stream the whole file, see _drop_body).

        The request keeps the retry policy of the http client (a transport
        error is retried: a one-off blip of the network must not discard a
        candidate) and uses the short budget of the domain (PROBE_TIMEOUT): an
        answer slower than the budget is not usable.

        Args:
            url (str): Base url of the mirror
            path (str): Path of the request to probe
            headers (dict, optional): Request headers

        Raises:
            httpx2.HTTPError: If the mirror does not serve the path: a
                transport error of every attempt, or the status error of the
                answer
        """
        import httpx2
        try:
            await self._http.head(
                f'{url}{path}', headers=headers, timeout=AsyncHttpClient.PROBE_TIMEOUT)
            return
        except httpx2.HTTPStatusError as e:
            if e.response.status_code not in self.HEAD_UNSUPPORTED:
                raise
        # the server does not support HEAD (405 / 501): a one-byte range GET is
        # the smallest real request, its status is the availability. The request
        # runs outside the except block: the block keeps the handling of the
        # status error only
        await self._http.stream(
            f'{url}{path}', self._drop_body,
            headers={**(headers or {}), 'Range': 'bytes=0-0'},
            timeout=AsyncHttpClient.PROBE_TIMEOUT)

    @staticmethod
    async def _drop_body(response):
        """
        The consumer of a probe that reads no body: the status of the response
        is the whole answer (the client classified it before the consumer), the
        transfer is dropped with the open response.

        Args:
            response (httpx2.Response): The open response to drop
        """

    async def get_bytes(self, url, path, headers=None, timeout=None):
        """
        Get the body of one path on one mirror: the real request of the flow.

        A request that carries a Range header must be answered with the range
        (206): a 200 means the server ignored the range (the whole pack would
        be transferred for every file of it), so the mirror is not usable
        (RangeUnsupportedError) and its body is never read - the consumer
        raises before reading, the open response is dropped with the attempt.
        A transport error is retried by the http client (see
        AsyncHttpClient.request), every attempt restarts the transfer and the
        buffer of a failed attempt is dropped with it.

        Args:
            url (str): Base url of the mirror
            path (str): Path of the request
            headers (dict, optional): Request headers, e.g. the range
            timeout (float | httpx2.Timeout, optional): Request timeout, the
                default timeout of the http client when not given (a range of
                a pack may be large, a slow transfer must not be taken for a
                stall). The short probe budget is passed for a small path
                (latest.pack), see ServerFile

        Returns:
            bytes: The body of the response

        Raises:
            httpx2.HTTPError: If the request fails
            RangeUnsupportedError: If the mirror ignored a range request
        """
        collected = []

        async def consume(response):
            if headers is not None and 'Range' in headers and response.status_code == 200:
                # a request that carries a Range header must be answered with
                # the range: a 200 means the server ignored it
                raise RangeUnsupportedError(
                    f'The mirror does not support range requests: {response.url}')
            # the buffer is local until the transfer completes: a failed
            # attempt must leave nothing behind for the retry
            chunks = [chunk async for chunk in response.aiter_bytes()]
            collected.clear()
            collected.extend(chunks)

        await self._http.stream(f'{url}{path}', consume, headers=headers, timeout=timeout)
        return b''.join(collected)
