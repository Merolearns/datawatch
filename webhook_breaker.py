"""Webhook circuit breaker and half-open probe.

Extracted verbatim from webhook_guards.py (track HK).
webhook_guards re-exports every name here, so existing
callers are unchanged. Patch targets for tests are this
module, where the code now lives: the circuit constants
and _circuit_conn in particular. The shared guard lock
comes from webhook_hourly, so breaker mirror state and
hourly counters stay under one lock.
"""

import logging
import sqlite3
import time

import dbconn
import timeutil
from webhook_hourly import _webhook_guard_lock

logger = logging.getLogger("webhook_guards")


# Hidden-cost guard (track CF): alert webhooks are outbound work a
# runaway alert loop could multiply. Hard hourly caps stop dispatch
# per dataset and across the app, and five consecutive failed
# deliveries open a per-dataset circuit breaker for fifteen minutes
# so a dead endpoint is not retried by every alert. Hourly cap
# state persists in the app database (track CL), like circuit
# breaker state (track CI), so a restart cannot refill the hourly
# budget or reopen a dead endpoint early; the in-process copies
# are only a fallback when the database cannot be read, and are
# keyed by database path so test databases stay isolated.
# Breaker failures decay (track CL): a failure older than one
# hour stops counting toward the consecutive threshold, so five
# failures spread over days no longer pause a healthy endpoint.
WEBHOOK_CIRCUIT_FAILURES = 5
WEBHOOK_CIRCUIT_OPEN_SECONDS = 900
WEBHOOK_CIRCUIT_DECAY_SECONDS = 3600
# Half-open probe (track CN): when a pause expires, one
# probe delivery is admitted to prove the endpoint again;
# other alerts drop until the probe resolves. A probe
# that never resolves releases its claim after this long
# so a crash cannot wedge the breaker half-open forever.
WEBHOOK_CIRCUIT_PROBE_SECONDS = 60
_webhook_failures = {}
_webhook_open_until = {}
_webhook_probe_until = {}
_webhook_circuit_dbs = set()


def _circuit_conn(db_path):

    conn = dbconn.connect(str(db_path), rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS webhook_circuit ("
        "dataset_id INTEGER PRIMARY KEY, "
        "failures INTEGER NOT NULL DEFAULT 0, "
        "open_until REAL NOT NULL DEFAULT 0, "
        "last_failure_at REAL NOT NULL DEFAULT 0, "
        "probe_until REAL NOT NULL DEFAULT 0)")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(webhook_circuit)")}
    if "last_failure_at" not in columns:
        # Pre-decay table (track CL). Existing rows get 0,
        # an unknown failure time, which decays on the
        # next failure instead of counting forever.
        conn.execute(
            "ALTER TABLE webhook_circuit ADD COLUMN "
            "last_failure_at REAL NOT NULL DEFAULT 0")
    if "probe_until" not in columns:
        # Pre-half-open table (track CN). Existing rows
        # get 0: no probe claimed.
        conn.execute(
            "ALTER TABLE webhook_circuit ADD COLUMN "
            "probe_until REAL NOT NULL DEFAULT 0")
    return conn


def _circuit_state_persisted(db_path, dataset_id):
    """(open_until, probe_until) from the database, (0, 0)
    when no row exists, None when unreadable."""
    try:
        conn = _circuit_conn(db_path)
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?", (dataset_id,)).fetchone()
            conn.commit()
            if not row:
                return (0.0, 0.0)
            return (row[0] or 0.0, row[1] or 0.0)
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _claim_probe_persisted(db_path, dataset_id):
    """Atomically claim the half-open probe slot after a
    pause expires. Returns the claim expiry, or None when
    another delivery already holds the probe (or the row
    changed under us)."""
    now = time.time()
    claim_until = now + WEBHOOK_CIRCUIT_PROBE_SECONDS
    try:
        conn = _circuit_conn(db_path)
        try:
            cur = conn.execute(
                "UPDATE webhook_circuit "
                "SET probe_until = ? "
                "WHERE dataset_id = ? "
                "AND open_until > 0 AND open_until <= ? "
                "AND probe_until <= ?",
                (claim_until, dataset_id, now, now))
            conn.commit()
            if cur.rowcount == 1:
                return claim_until
            return None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _release_probe_persisted(db_path, dataset_id,
                             claim_until):
    """Give back a probe claim this admission took but did
    not use (an hourly cap stopped the dispatch), so the
    next alert can probe instead of waiting out the
    claim. Only the exact claim is released."""
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute(
                "UPDATE webhook_circuit SET probe_until = 0 "
                "WHERE dataset_id = ? AND probe_until = ?",
                (dataset_id, claim_until))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def _renew_probe_claim(db_path, dataset_id, probe_claim):
    """Revalidate a queued probe claim at delivery time
    (track CP review): a probe that sat in the queue
    past its claim renews only if it still owns the
    slot; a successor claim means this delivery drops
    instead of becoming a second probe. Returns the
    claim to deliver under, or None to drop."""
    if probe_claim is None:
        return None
    key = (str(db_path), dataset_id)
    if probe_claim[0] == "mirror":
        with _webhook_guard_lock:
            current = _webhook_probe_until.get(key, 0.0)
            if current != probe_claim[1]:
                return None
            if current > time.monotonic():
                return probe_claim
            _webhook_probe_until[key] = (
                time.monotonic()
                + WEBHOOK_CIRCUIT_PROBE_SECONDS)
            return ("mirror", _webhook_probe_until[key])
    now = time.time()
    # Verify ownership in the database even when the
    # claim looks unexpired: it may have expired in the
    # queue and a successor may hold the slot now.
    claim_until = max(
        probe_claim[1],
        now + WEBHOOK_CIRCUIT_PROBE_SECONDS)
    try:
        conn = _circuit_conn(db_path)
        try:
            cur = conn.execute(
                "UPDATE webhook_circuit "
                "SET probe_until = ? "
                "WHERE dataset_id = ? "
                "AND probe_until = ? "
                "AND open_until > 0 AND open_until <= ?",
                (claim_until, dataset_id,
                 probe_claim[1], now))
            conn.commit()
            if cur.rowcount != 1:
                return None
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    with _webhook_guard_lock:
        _webhook_probe_until[key] = (
            time.monotonic()
            + WEBHOOK_CIRCUIT_PROBE_SECONDS)
    return ("db", claim_until)


def _note_webhook_outcome(db_path, dataset_id, result,
                          probe_claim=None, bypass=False):
    if not isinstance(result, dict):
        return
    key = (str(db_path), dataset_id)
    opened = False
    failures = None
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                "SELECT failures, last_failure_at, "
                "open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?",
                (dataset_id,)).fetchone()
            # Generation binding (track CN review): an
            # outcome closes or reopens the breaker only
            # for the probe generation that admitted it,
            # or a privileged test send. A stale queued
            # outcome must not steal a successor probe.
            claim_matches = bool(
                probe_claim and row and (
                    (probe_claim[0] == "db"
                     and row[3] == probe_claim[1])
                    or (probe_claim[0] == "mirror"
                        and not row[3])))
            if result.get("ok"):
                stale = bool(
                    row and not bypass
                    and not claim_matches
                    and (row[2] > now
                         or (row[2] > 0 and row[3] > now)))
                if not stale:
                    conn.execute(
                        "DELETE FROM webhook_circuit "
                        "WHERE dataset_id = ?", (dataset_id,))
                else:
                    conn.commit()
                    return
            else:
                if row and row[2] > now:
                    # Already paused: a queued delivery
                    # failing now must not extend the
                    # pause or count toward reopening.
                    # Admission already stops new work;
                    # the pause ends at the named time.
                    conn.execute(
                        "UPDATE webhook_circuit SET "
                        "last_failure_at = ? "
                        "WHERE dataset_id = ?",
                        (now, dataset_id))
                    conn.commit()
                    with _webhook_guard_lock:
                        _webhook_failures.pop(key, None)
                    return
                if row and row[2] > 0 and \
                        not (bypass or claim_matches):
                    # Stale failure from an earlier
                    # generation: a successor probe owns
                    # the breaker now; do not reopen or
                    # clear its claim.
                    conn.commit()
                    return
                if row and row[2] > 0:
                    # Half-open probe failed (track CN):
                    # the pause had expired and this
                    # delivery was proving the endpoint.
                    # Reopen for a full pause instead of
                    # counting one failure and letting
                    # the next alert straight through.
                    conn.execute(
                        "UPDATE webhook_circuit SET "
                        "failures = 0, open_until = ?, "
                        "probe_until = 0, "
                        "last_failure_at = ? "
                        "WHERE dataset_id = ?",
                        (now + WEBHOOK_CIRCUIT_OPEN_SECONDS,
                         now, dataset_id))
                    conn.commit()
                    opened = True
                    with _webhook_guard_lock:
                        _webhook_circuit_dbs.add(
                            str(db_path))
                        _webhook_failures.pop(key, None)
                        _webhook_probe_until.pop(key, None)
                        _webhook_open_until[key] = (
                            time.monotonic()
                            + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    logger.warning(
                        "event=webhook_circuit_open "
                        "dataset_id=%s seconds=%s",
                        dataset_id,
                        WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    return
                # Decay (track CL): only failures inside
                # the last hour count as consecutive. A
                # stored count with no failure time
                # (pre-decay row) decays the same way.
                if row and row[1] and now - row[1] <= \
                        WEBHOOK_CIRCUIT_DECAY_SECONDS:
                    failures = row[0] + 1
                else:
                    failures = 1
                if failures >= WEBHOOK_CIRCUIT_FAILURES:
                    conn.execute(
                        "INSERT INTO webhook_circuit "
                        "(dataset_id, failures, open_until, "
                        "last_failure_at) "
                        "VALUES (?, 0, ?, ?) "
                        "ON CONFLICT(dataset_id) "
                        "DO UPDATE SET failures = 0, "
                        "open_until = excluded.open_until, "
                        "probe_until = 0, "
                        "last_failure_at = "
                        "excluded.last_failure_at",
                        (dataset_id,
                         now + WEBHOOK_CIRCUIT_OPEN_SECONDS,
                         now))
                    opened = True
                else:
                    conn.execute(
                        "INSERT INTO webhook_circuit "
                        "(dataset_id, failures, open_until, "
                        "last_failure_at) "
                        "VALUES (?, ?, 0, ?) "
                        "ON CONFLICT(dataset_id) "
                        "DO UPDATE SET "
                        "failures = excluded.failures, "
                        "last_failure_at = "
                        "excluded.last_failure_at",
                        (dataset_id, failures, now))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=webhook_circuit_persist_failed error_type=%s",
            type(exc).__name__)
        with _webhook_guard_lock:
            mirror_claim = bool(
                probe_claim and probe_claim[0] == "mirror"
                and _webhook_probe_until.get(key)
                == probe_claim[1])
            if result.get("ok"):
                stale = bool(
                    not bypass and not mirror_claim
                    and (time.monotonic()
                         < _webhook_open_until.get(key, 0.0)
                         or (0 < _webhook_open_until.get(
                             key, 0.0)
                             <= time.monotonic()
                             and time.monotonic()
                             < _webhook_probe_until.get(
                                 key, 0.0))))
                if stale:
                    return
                _webhook_failures.pop(key, None)
                _webhook_open_until.pop(key, None)
                _webhook_probe_until.pop(key, None)
                return
            if _webhook_open_until.get(key, 0.0) > 0 and \
                    time.monotonic() >= \
                    _webhook_open_until[key] and \
                    (bypass or mirror_claim):
                # Half-open probe failed with the
                # database unreadable: reopen in the
                # mirror for a full pause (track CN).
                _webhook_open_until[key] = (
                    time.monotonic()
                    + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                _webhook_probe_until.pop(key, None)
                _webhook_failures.pop(key, None)
                opened = True
                failures = None
                count = None
            elif _webhook_open_until.get(key, 0.0) > 0 and \
                    time.monotonic() >= \
                    _webhook_open_until[key]:
                # Stale generation failure; successor
                # probe owns the mirror breaker.
                return
            else:
                count, last = _webhook_failures.get(
                    key, (0, 0.0))
            if count is not None:
                if last and time.monotonic() - last <= \
                        WEBHOOK_CIRCUIT_DECAY_SECONDS:
                    failures = count + 1
                else:
                    failures = 1
                if failures >= WEBHOOK_CIRCUIT_FAILURES:
                    _webhook_open_until[key] = (
                        time.monotonic()
                        + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    _webhook_failures.pop(key, None)
                    opened = True
                else:
                    _webhook_failures[key] = (
                        failures, time.monotonic())
    with _webhook_guard_lock:
        _webhook_circuit_dbs.add(str(db_path))
        # Mirror every outcome in-process so a later database
        # read failure falls back to real state, not a reset.
        if result.get("ok"):
            _webhook_failures.pop(key, None)
            _webhook_open_until.pop(key, None)
            _webhook_probe_until.pop(key, None)
        elif opened:
            _webhook_failures.pop(key, None)
            _webhook_open_until[key] = (
                time.monotonic() + WEBHOOK_CIRCUIT_OPEN_SECONDS)
        elif failures is not None:
            _webhook_failures[key] = (
                failures, time.monotonic())
    if opened:
        logger.warning(
            "event=webhook_circuit_open dataset_id=%s seconds=%s",
            dataset_id, WEBHOOK_CIRCUIT_OPEN_SECONDS)


def webhook_circuit_resume(db_path, dataset_id):
    """ISO UTC time the dataset's webhook pause ends, or None.

    Reads the persisted breaker first; when the database is
    unreadable, falls back to the in-process mirror so the
    dataset page still names a resume time.
    """
    import datetime

    try:
        conn = _circuit_conn(db_path)
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?", (dataset_id,)).fetchone()
            conn.commit()
        finally:
            conn.close()
        if row and row[0] > time.time():
            return datetime.datetime.fromtimestamp(
                row[0], datetime.timezone.utc).isoformat()
        if row:
            return None
    except sqlite3.Error:
        pass
    with _webhook_guard_lock:
        until = _webhook_open_until.get(
            (str(db_path), dataset_id), 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        return None
    return (
        timeutil.utc_now()
        + datetime.timedelta(seconds=remaining)).isoformat()


def webhook_circuit_probe_until(db_path, dataset_id):
    """ISO UTC time the half-open probe claim ends, or
    None when no probe is in flight (track CN). Separate
    from the pause resume time so the dataset page can
    say a recovery test is running instead of implying
    sending resumes at that time."""
    import datetime

    state = _circuit_state_persisted(db_path, dataset_id)
    if state is not None:
        open_until, probe_until = state
        if open_until > 0 and open_until <= time.time() \
                and probe_until > time.time():
            return datetime.datetime.fromtimestamp(
                probe_until,
                datetime.timezone.utc).isoformat()
        return None
    with _webhook_guard_lock:
        until = _webhook_probe_until.get(
            (str(db_path), dataset_id), 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        return None
    return (
        timeutil.utc_now()
        + datetime.timedelta(seconds=remaining)).isoformat()


def reset_webhook_circuit(db_path, dataset_id):
    """Clear one dataset's breaker, e.g. after its webhook URL
    changes: a new endpoint must not inherit the old one's
    pause."""
    with _webhook_guard_lock:
        _webhook_failures.pop((str(db_path), dataset_id), None)
        _webhook_open_until.pop((str(db_path), dataset_id), None)
        _webhook_probe_until.pop((str(db_path), dataset_id), None)
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute(
                "DELETE FROM webhook_circuit WHERE dataset_id = ?",
                (dataset_id,))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=webhook_circuit_reset_failed error_type=%s",
            type(exc).__name__)
