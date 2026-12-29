"""
The selection record of the probes, in the shared gui.db (MirrorRecordTable).

The record is the hint of the machine network environment: which mirror of a
candidate set served the last probe, and when the hint expires. It is keyed by
(scene, name): the scene is the usage domain of the candidate set ('repo',
'pypi', 'dns', ...), the name is the identity of the set inside the scene (the
DeployJob(name=...) key of the pack channels, '' for a set of its own).

    load_result('repo', 'alas', mirrors)     the mirror recorded for the set, '' when
                                             there is no usable record, EXHAUSTED when
                                             the set is recorded as exhausted
    save_result('repo', 'alas', mirrors, 'tencent-cos')   record a winner

The record is only a hint, never a correctness dependency: a missing, stale or
expired record only makes the next probe run (a few requests), the update works
without it. It is written after a probe selected a mirror (see the flavors) and
only while digest matches the mirror structure: editing the mirror list of a
deployment invalidates the record of every client, so the edit takes effect.

A record expires after a random 1~1.5 days (RECORD_TTL): an expired record is
read as '' and the next flow probes again, so the selection follows the network
environment (a mirror that came back becomes the selection again, a better one
is picked up) within about a day, and the random moment spreads the re-probes
of a client fleet in time. The record stores the name only, the url is always
read from the configuration: a tampered database cannot point a request at an
arbitrary host, it can only make a probe run.

A record may also carry the exhaustion sentinel (EXHAUSTED_RESULT, see
save_exhausted()): every mirror of the set failed at the network level and a
consumer with an alternative source should try that source first. The marker
is no mirror name; load_result() converts it to the falsy EXHAUSTED object, so
a flow that only tests the name for truth probes the set as usual and a
consumer that knows the sentinel recognises it by identity. It lives under the
same key, digest and lifetime as a selection.

The functions are synchronous (sqlite3 is), the flavors call them directly
(sync) or through trio.to_thread.run_sync (async). Every failure of the
database degrades: a read fails to '' and a write only logs a warning, the
probe of the flow continues without the hint. No transaction spans a probe and
no lock protects the row: the write is a single UPSERT (the SQLite write lock
lives microseconds), two processes writing at once end with the last winner,
and both winners are mirrors that were usable (the write is called after a
probe). The in-process deduplication of the probes is the probe_lock of the
flavors, not a database lock.
"""
import sqlite3
from random import randint
from time import time

import msgspec

from alasio.config.table.base import AlasioGuiDB
from alasio.logger import logger

# lifetime bounds of a record in seconds, (min, max): save_result() writes
# expire = now + randint(*RECORD_TTL), the record expires after 1~1.5 days and
# the next flow probes again. An expired record is only a hint that is not an
# error (the update still works), it makes the selection follow the network
# environment: a mirror that came back becomes the selection again, a better
# one is picked up. The random moment spreads the re-probes of a client fleet
# in time, a fixed lifetime would make every client probe at the same moment.
# The bounds are epoch seconds (UTC based): a timezone or a daylight saving
# shift never enters the arithmetic, only a system clock adjustment can (see
# load_result)
RECORD_TTL = (86400, 129600)  # 1 ~ 1.5 days

# The marker stored in the result column of the record of a candidate set that
# failed at the network level (see save_exhausted): outside the mirror name
# grammar of probe_mirrors (a name starts with an alphanumeric), so it never
# names a mirror
EXHAUSTED_RESULT = '!'


class Exhausted:
    """
    The exhaustion sentinel load_result() returns for a set recorded as
    exhausted (see save_exhausted).

    It is falsy and names no mirror: a flow that only tests the record for
    truth (`if name:`) treats the set as unselected and probes as usual,
    while a consumer that has an alternative source recognises the sentinel
    with `is EXHAUSTED`. The record stores EXHAUSTED_RESULT, the marker this
    module converts on read.
    """
    __slots__ = ()

    def __bool__(self):
        return False

    def __repr__(self):
        return 'EXHAUSTED'


# The single sentinel object returned by load_result() for an exhausted set
EXHAUSTED = Exhausted()


def key_text(scene, name):
    """
    The key of one candidate set as the logs print it: `scene` when the set
    has no name of its own, `scene/name` otherwise. The backquotes keep the
    key apart from the words of the message (a scene is a plain word).

    Args:
        scene (str): Usage domain of the set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed

    Returns:
        str: The key of the set, e.g. '`repo`', '`repo/alas`'
    """
    if name:
        return f'`{scene}/{name}`'
    return f'`{scene}`'


class MirrorRecord(msgspec.Struct):
    """
    The selected mirror of one candidate set in gui.db.
    """
    id: int = 0
    # usage domain of the candidate set: 'repo', 'pypi', 'dns', ...
    scene: str = ''
    # identity of the set inside the scene, the DeployJob(name=...) key of the
    # pack channels, '' for a set of its own
    name: str = ''
    # fingerprint of the mirror structure the result was selected for
    digest: str = ''
    # name of the mirror that worked last
    result: str = ''
    # expiration of the record, unix seconds (epoch, UTC based: a timezone or a
    # daylight saving shift never enters the arithmetic): the writer sets it to
    # now + a random RECORD_TTL, a record at or before now is expired (the 0 of
    # a row written by an older version is always expired)
    expire: int = 0


class MirrorRecordTable(AlasioGuiDB):
    """
    The selected mirror of one candidate set, one row per (scene, name).
    """
    TABLE_NAME = 'mirror_record'
    CREATE_TABLE = """
        CREATE TABLE "{TABLE_NAME}" (
        "id" INTEGER NOT NULL,
        "scene" TEXT NOT NULL,
        "name" TEXT NOT NULL,
        "digest" TEXT NOT NULL,
        "result" TEXT NOT NULL,
        "expire" INTEGER NOT NULL,
        PRIMARY KEY ("id"),
        UNIQUE ("scene", "name")
    );
    """
    MODEL = MirrorRecord


def _table(table=None):
    """
    The record table of a call: the injected one, or the gui.db table.

    Args:
        table (AlasioGuiDB-like, optional): Injected table, e.g. the
            in-memory table of the tests. Defaults to None, the real
            MirrorRecordTable (a singleton, created on first use)

    Returns:
        MirrorRecordTable: The table to read or write
    """
    return MirrorRecordTable() if table is None else table


def load_result(scene, name, mirrors, table=None):
    """
    The mirror this candidate set last selected, '' when there is no usable
    record, or the falsy EXHAUSTED sentinel when the set is recorded as
    exhausted.

    A record is usable when it is not stale and not expired:

    - a record of another mirror structure (digest mismatch, the set
      was edited) is ignored. The digest mismatch is logged (INFO): the
      mirror list of the deployment was probably edited, and the re-probe
      that follows is worth seeing;
    - the exhaustion marker of save_exhausted() is returned as the EXHAUSTED
      object: it is no mirror name, so a caller that tests the result for
      truth treats the set as unselected and probes as usual, and a caller
      that knows the sentinel recognises it for an alternative source;
    - a result that names no mirror this set has (a mirror removed from the
      list) is ignored;
    - a record past its expiration is ignored: the caller probes again
      and, when the same mirror wins, writes a fresh record;
    - a record expiring further in the future than the max of
      RECORD_TTL cannot be written by this code - a tampered record or
      an abnormal clock - and is ignored too instead of pinning the
      machine;
    - a single mirror set has no record: there is no selection to
      remember, the reader skips the database.

    The read is blocking sqlite IO, the async flavors call it through a
    worker thread. A failure of the database degrades to '' with a
    warning: the record is an optimization of the selection only.

    Args:
        scene (str): Usage domain of the candidate set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed
        mirrors (Mirrors): Candidate structure the record is checked
            against (its digest and its names)
        table (AlasioGuiDB-like, optional): Injected table for the
            tests. Defaults to None, the real MirrorRecordTable

    Returns:
        str | Exhausted: The recorded mirror name, '' when the caller has to
            probe, EXHAUSTED when the set is recorded as exhausted
    """
    row = _usable_row(scene, name, mirrors, table)
    if row is None:
        return ''
    if row.result == EXHAUSTED_RESULT:
        return EXHAUSTED
    if row.result not in mirrors.urls:
        # a mirror the set no longer has selects nothing, the caller probes
        return ''
    return row.result


def _usable_row(scene, name, mirrors, table=None):
    """
    The record row of a candidate set when it is still applicable.

    A row is usable when the mirror structure matches its digest and the
    record is neither expired nor expiring further in the future than the
    max of RECORD_TTL. A row that is not usable is logged with the reason:
    the flow probes again instead of using it.

    Args:
        scene (str): Usage domain of the candidate set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed
        mirrors (Mirrors): Candidate structure the record is checked
            against (its digest)
        table (AlasioGuiDB-like, optional): Injected table for the tests.
            Defaults to None, the real MirrorRecordTable

    Returns:
        MirrorRecord | None: The usable row, None when there is no usable
            record
    """
    if mirrors.single:
        return None
    try:
        row = _table(table).select_one(scene=scene, name=name)
    except sqlite3.Error as e:
        # the record is an optimization of the selection only, a
        # broken database must not break the update
        logger.warning(f'Failed to read the mirror record of {key_text(scene, name)}: {e}')
        return None
    if row is None:
        return None
    if row.digest != mirrors.digest:
        # the mirror structure was edited since the record was written (a
        # mirror added, removed or reordered): the record selects for another
        # set, the flow probes again
        logger.info(
            f'Mirror record of {key_text(scene, name)} is of another mirror structure, '
            f'selecting again: {row.result}')
        return None
    now = int(time())
    if row.expire <= now:
        # the record is expired: select the mirror again, a mirror
        # that came back, or a better one, is picked up then
        logger.info(
            f'Mirror record of {key_text(scene, name)} is expired, selecting again: {row.result}')
        return None
    if row.expire > now + RECORD_TTL[1]:
        # no version of this code writes a record that expires
        # further in the future: a tampered record or an abnormal
        # clock must not pin the machine, ignore the record
        logger.warning(
            f'Mirror record of {key_text(scene, name)} expires too far in the future, ignored: '
            f'{row.result}, expire {row.expire}')
        return None
    return row


def save_result(scene, name, mirrors, result, table=None):
    """
    Record the mirror a probe selected, with an expiration of
    randint(*RECORD_TTL) seconds from now: the next flow probes again
    once it is reached (see the constants).

    The write is a single UPSERT of the (scene, name) row: it cannot
    lose another column and needs no lock, concurrent writers end with
    the last winner (every winner was usable, see the module note). A
    single mirror set is not recorded (no selection to remember) and a
    name outside the set is a caller bug.

    The write is blocking sqlite IO, the async flavors call it through
    a worker thread. A failure of the database only logs a warning:
    the update works without the record, it just probes every flow.

    Args:
        scene (str): Usage domain of the candidate set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed
        mirrors (Mirrors): Candidate structure the result belongs to
        result (str): Mirror name selected by the probe
        table (AlasioGuiDB-like, optional): Injected table for the
            tests. Defaults to None, the real MirrorRecordTable

    Raises:
        ValueError: If the result is not a mirror of the structure
    """
    if mirrors.single:
        return
    if result not in mirrors.urls:
        raise ValueError(f'Unknown mirror: {result!r}')
    expire = int(time()) + randint(*RECORD_TTL)
    try:
        _table(table).upsert_row(
            MirrorRecord(
                scene=scene, name=name, digest=mirrors.digest, result=result, expire=expire),
            conflicts=('scene', 'name'), updates=('digest', 'result', 'expire'),
        )
    except sqlite3.Error as e:
        logger.warning(f'Failed to record the mirror of {key_text(scene, name)}: {e}')


def save_exhausted(scene, name, mirrors, table=None):
    """
    Record that every mirror of a candidate set failed at the network level.

    The marker EXHAUSTED_RESULT is written as the result of the existing
    record of (scene, name), with an expiration of randint(*RECORD_TTL)
    seconds from now: it is no mirror name, and load_result() converts it to
    the falsy EXHAUSTED object. A flow that only tests the record for truth
    probes the set as usual, while a consumer that knows the sentinel (e.g.
    PipPypi and its provide mirrors) tries its alternative source first until
    the record expires or the mirror structure changes. A probe that later
    selects a mirror again writes a real name over the marker (save_result).

    The write is a single UPSERT of the (scene, name) row, like save_result.
    A single mirror set has no record to write and does nothing. A failure
    of the database only logs a warning: the record is an optimization of
    the selection only.

    Args:
        scene (str): Usage domain of the candidate set, e.g. 'repo'
        name (str): Identity of the set inside the scene, '' allowed
        mirrors (Mirrors): Candidate structure that was exhausted
        table (AlasioGuiDB-like, optional): Injected table for the
            tests. Defaults to None, the real MirrorRecordTable
    """
    if mirrors.single:
        return
    expire = int(time()) + randint(*RECORD_TTL)
    try:
        _table(table).upsert_row(
            MirrorRecord(
                scene=scene, name=name, digest=mirrors.digest, result=EXHAUSTED_RESULT,
                expire=expire),
            conflicts=('scene', 'name'), updates=('digest', 'result', 'expire'),
        )
    except sqlite3.Error as e:
        logger.warning(
            f'Failed to record the exhausted mirrors of {key_text(scene, name)}: {e}')
