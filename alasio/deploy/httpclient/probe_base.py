"""
Shared design of the mirror probes: the identity of one probe and the flow the
flavors implement.

A probe is one candidate set (Mirrors) with an identity inside its scene:

    ProbeBase(mirrors, name='')      name: the DeployJob(name=...) key of the set
    ServerFile.SCENE = 'repo'        scene: the usage domain, a class attribute

The identity keys the selection record (probe_db), the in-process probe lock
and the logs of a probe: (scene, name), printed as `scene` for a set of its
own and `scene/name` for a named one (see ProbeBase.key). The unit of a probe
is the path of the request it
serves: the engine keys its bookkeeping with it (one probe per path per
instance) and the domain declares what a candidate must answer to serve it
(probe_function). A subclass overrides SCENE and implements the flow below;
the transfer and the concurrency are the flavor (probe_async for trio callers,
probe_sync for synchronous ones).

The flow of one request of a flow (the flavors implement it in probe_async and
probe_sync):

- a usable record (probe_db.load_result) is the answer: the request goes to
  the recorded mirror, no probe runs;
- without a record the selection race of the path runs first, under the
  flavor's probe_lock and with a second record read inside the lock (another
  flow of the process may just have probed and recorded). The race selects a
  candidate; the winner is committed (probe_db.save_result, the mirror of the
  instance and the [Mirror] log) only when it serves the request: the probe
  that was the request itself commits inside probe(), the work of the flow
  commits a HEAD winner once the work succeeds. A selection winner whose work
  fails is not committed and nothing is logged for it; the payload of the
  probe is handed over to the work of the flow when the probe was the request
  itself (see probe_function);
- a failed request (the failure types the domain declares) leaves the mirror
  out of the path and falls back to the remaining candidates; the work failure
  is logged with its reason (stringify_event) like a failed probe. The
  selection race and the fallback are two applications of one engine
  (chains()): one chain per group, the chains run together, the members of a
  chain are tried in the declared order, the first candidate that serves the
  path wins and the other chains are cancelled. The fallback leaves out the
  candidate that failed the work and the candidates whose probe already failed
  in this request; it probes a candidate and then works on it, and a failed
  work of a candidate is logged with its reason too. The mirror that finally
  serves the path is committed as the selection of the instance (see
  probe_db.save_result and the [Mirror] log), whether it came from the
  selection race or from the fallback. When no candidate is left or every
  chain fails, the fallback raises the failure that triggered it (the work
  failure of the resolved mirror). The outcome of the fallback is always
  logged: success logs `Mirror "x" served "{path}"` and the [Mirror] of the
  commit, a total failure logs `Failed to fetch ...: no mirror is usable`, a
  bug of the flow logs `Failed to fetch ...: <stringify_event(e)>` and
  propagates as-is;
- the candidate probe failures of one request are shared by its selection
  race and its fallback (the probe_failures table of fetch()): a candidate is
  probed at most once per request, a failure the selection race learned is
  reused by the fallback instead of probing the candidate again;
- a path an earlier request of this instance probed or fell back on is not
  tried again: the failure of the work is raised as the answer (one probe and
  one fallback per path per instance).

Every entry of the flow is best effort about the record: the database is a
hint, a failure of it only makes the next probe run (probe_db).

The record of a set also carries the exhaustion sentinel (probe_db.EXHAUSTED):
a flow that knows every mirror of the set failed at the network level marks it
with mark_exhausted(). load_record() answers the falsy EXHAUSTED object for the
record: the flows of this module test the name for truth, so they probe the
set as usual and overwrite the record when a mirror serves a request; a
consumer that has an alternative source recognises the object by identity and
skips the set while the record is usable. The sentinel is the same record (same
key, digest and lifetime) and names no mirror.
"""
from alasio.deploy.httpclient import probe_db
from alasio.deploy.httpclient.probe_mirrors import Mirrors


class CandidateUnusable(Exception):
    """
    Internal signal of the chain engine: the candidate cannot serve the path of
    the request, the chain moves on to its next member.

    The failure of the candidate is carried by the exception chain
    (`raise CandidateUnusable(e) from e`), the engine only needs the signal.
    """


class ChainsExhausted(Exception):
    """
    Internal signal of the chain engine: every chain of the request failed.

    The engine carries no failure records out: the selection race summarizes
    the failed candidates from the probe_failures table of the request, the
    fallback keeps the failure that triggered it.
    """


class ProbeBase:
    """
    The identity of one probe and the shape of the flow its flavor implements.

    Attributes:
        mirrors (Mirrors): The candidate structure of this probe
        name (str): Identity of the set inside the scene, '' allowed
        SCENE (str): Usage domain of the set, part of the record key
    """

    # the usage domain of the candidate set: 'repo' (the pack channels),
    # 'pypi', 'dns', ... It is part of the key of the selection record and of
    # the probe lock; a subclass overrides it. The default is a namespace of
    # the module itself, a subclass that forgets to override it never writes
    # into (or reads from) the record of another domain
    SCENE = 'probe'

    # the table of the selection record (probe_db): None selects the real
    # gui.db table (a singleton), the tests inject their in-memory table here
    RECORD_TABLE = None

    def __init__(self, mirrors, name=''):
        """
        Args:
            mirrors (Mirrors | str | dict): The candidate structure, see
                Mirrors.from_input() for the accepted forms
            name (str): Identity of this candidate set inside its scene: the
                DeployJob(name=...) key of the pack channels, '' for a set of
                its own. Part of the key of the record and of the probe lock.
                Defaults to ''
        """
        self.mirrors = Mirrors.from_input(mirrors)
        self.name = name
        # the mirror resolved for this instance (the record, or a probe of this
        # instance), '' until a request resolves it, see the flavor's resolve()
        self._mirror = ''
        # paths of the requests this instance already probed: one probe per
        # path per instance, shared by the probe of the first request and the
        # re-probe of a failed request
        self._probed = set()

    @property
    def key(self):
        """
        The identity of this candidate set as the logs print it, see
        probe_db.key_text(): `scene` for a set of its own, `scene/name` for a
        named one.

        Returns:
            str: The key of this set, e.g. '`repo`', '`repo/alas`'
        """
        return probe_db.key_text(self.SCENE, self.name)

    @property
    def mirror_url(self):
        """
        Url of the mirror resolved for this instance.

        The mirror is resolved by the record of the machine or by a probe of
        the first request, see the flavor's resolve().

        Returns:
            str: The url of the resolved mirror, '' when no mirror is resolved
                yet
        """
        return self.mirrors.url_of(self._mirror)

    # ------------------------------------------------------------------
    # The record (a hint, see probe_db): synchronous, the async flavor
    # wraps the calls in a worker thread
    # ------------------------------------------------------------------

    def load_record(self):
        """
        The mirror this candidate set last selected, '' when there is no
        usable record, or the falsy probe_db.EXHAUSTED sentinel when the set
        is recorded as exhausted.

        The sentinel is falsy, so a caller that only tests the result for
        truth (`if name:`) treats the set as unselected and probes as usual;
        a caller that knows the sentinel (`record is probe_db.EXHAUSTED`)
        recognises the exhaustion. The read is blocking sqlite IO, the async
        flavor calls it through a worker thread.

        Returns:
            str | Exhausted: The recorded mirror name, '' when a probe is
                needed, probe_db.EXHAUSTED when the set is recorded as
                exhausted
        """
        return probe_db.load_result(self.SCENE, self.name, self.mirrors, table=self.RECORD_TABLE)

    def save_record(self, result):
        """
        Record the mirror a probe of this instance selected.

        Args:
            result (str): Name of the winning mirror

        Raises:
            ValueError: If the name is not a mirror of the structure
        """
        probe_db.save_result(self.SCENE, self.name, self.mirrors, result, table=self.RECORD_TABLE)

    def mark_exhausted(self):
        """
        Record that every mirror of this candidate set failed at the network
        level (probe_db.save_exhausted).

        While the record is usable load_record() answers the falsy EXHAUSTED
        sentinel: the flows of this module probe the set as usual, a consumer
        that has an alternative source skips the set. A single mirror set has
        no record to write and does nothing. The write is blocking sqlite IO,
        the async flavor calls it through a worker thread.
        """
        probe_db.save_exhausted(self.SCENE, self.name, self.mirrors, table=self.RECORD_TABLE)

    # ------------------------------------------------------------------
    # The per-path bookkeeping (one probe per path per instance)
    # ------------------------------------------------------------------

    def was_probed(self, path):
        """
        Whether this instance already probed or fell back on a path (the probe
        of the first request, or the fallback of a failed one). A path is
        tried at most once per instance: a later failure of it is raised
        as-is instead of probing or falling back again (the network
        environment does not change between the requests of one flow).

        Args:
            path (str): Path of a request

        Returns:
            bool: True when the path was probed or fell back on by this
                instance
        """
        return path in self._probed

    def mark_probed(self, path):
        """
        Remember that this instance probed or fell back on a path (the probe
        of the first request and the fallback of a failure call this before
        their work, so a failure inside the race or the fallback cannot try
        the path again).

        Args:
            path (str): Path of a request
        """
        self._probed.add(path)

    # ------------------------------------------------------------------
    # The hooks of a flavor and of the domain
    # ------------------------------------------------------------------

    async def run(self, path, probes=None):
        """
        Race the candidates of every group for one path and return the first
        usable one: the selection phase of a request, an application of the
        chains engine of the flavor whose attempt of a candidate is its probe.
        A flavor method: the async one runs the chains in a trio nursery, the
        sync one in a thread pool. The fallback of a failed request is the
        second application of the same engine.

        Args:
            path (str): Path of the request the candidates are probed for
            probes (dict, optional): Outcome table of the candidate probes of
                the request, shared with the fallback, see the flavor's fetch().
                Defaults to None, a table of the race itself

        Returns:
            tuple[str, Any]: Name and payload of the winner. The payload
                is the payload of probe_function() (the bytes the probe
                fetched), None when the probe only proved the availability

        Raises:
            AllMirrorsFailedError: If no candidate of any group is usable,
                the message carries every failure
        """
        raise NotImplementedError

    def probe_function(self, name, url, path):
        """
        Probe one candidate for one path: what a candidate must answer to
        serve it, and the payload the flow consumes when the probe is the
        request itself.

        A domain method of the flavor: the async flavors implement it with
        async def and await it, the sync ones block. The default probe of a
        path is a HEAD (2xx = the candidate serves it) and yields None as
        its payload: the flow requests the path itself afterwards. A domain
        whose path is short and whose content must be validated on the spot
        overrides this method, fetches the path and returns its payload, so
        the flow reuses it (ServerFile and its latest.pack).

        Args:
            name (str): Candidate name, for the logs and the errors
            url (str): Candidate url
            path (str): Path of the request to probe

        Returns:
            Any: The payload of the probe, None when the flow requests the
                path itself

        Raises:
            Exception: The candidate is not usable when the function
                raises, the group falls through to its next member
        """
        raise NotImplementedError

    def request(self, name, url, path):
        """
        Make the plain request of a flow on a chosen mirror, the work of a
        flow that passes none of its own.

        A domain method of the flavor: the async flavors implement it with
        async def and await it, the sync ones block.

        Args:
            name (str): Mirror name the request goes to, for the logs
            url (str): Base url of that mirror
            path (str): Path of the request

        Returns:
            Any: The payload the flow consumes (the bytes of the path in
                the HTTP flavors, already parsed and validated by a domain
                that parses in its own work)

        Raises:
            Exception: The failure types the domain declares are classified
                by the flavor and make it probe the path again, anything
                else propagates as-is
        """
        raise NotImplementedError
