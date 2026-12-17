"""Mail circuit breaker and guard state (track GK).

Extracted verbatim from mailer.py: the persisted breaker
(failure counting with decay, half-open probe claims,
operator reset) plus the shared guard state and database
path registration the daily caps in mailer.py also use.
mailer re-exports every name here so existing callers are
unchanged. mail_circuit is canonical for patching
_circuit_conn and the CIRCUIT_* constants.
"""

import datetime
import json
import logging
import os
import sqlite3
import threading
import time

import dbconn
import timeutil

logger = logging.getLogger("mailer")

CIRCUIT_FAILURES = 5
CIRCUIT_OPEN_SECONDS = 900
CIRCUIT_DECAY_SECONDS = 3600
# Half-open probe claim lifetime (track CP): a probe
# that never resolves releases after this long.
CIRCUIT_PROBE_SECONDS = 60

_guard_lock = threading.Lock()
_guard = {"day": None, "pools": {}, "recipients": {},
          "consecutive_failures": 0, "open_until": 0.0,
          "last_failure_at": 0.0, "probe_until": 0.0}
_db_path = None


def set_db_path(db_path):
    """Register the app database path (called by create_app).

    Mail cap and circuit state persist there by default, with no
    extra environment variable to forget in production.
    """
    global _db_path
    _db_path = str(db_path) if db_path else None


def _guard_db_path():
    path = _db_path or os.environ.get(
        "DATAWATCH_DB", "").strip() or None
    # An in-memory database is a fresh empty database per
    # connection, so persisted guards there would reset on
    # every check; treat it as unavailable.
    if path == ":memory:":
        return None
    return path


def _circuit_conn():

    db_path = _guard_db_path()
    if not db_path:
        return None
    conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mail_circuit ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "failures INTEGER NOT NULL DEFAULT 0, "
        "open_until REAL NOT NULL DEFAULT 0, "
        "last_failure_at REAL NOT NULL DEFAULT 0, "
        "probe_until REAL NOT NULL DEFAULT 0)")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(mail_circuit)")}
    if "last_failure_at" not in columns:
        # Pre-decay table (track CL). The existing row
        # gets 0, an unknown failure time, which decays
        # on the next failure instead of counting
        # forever.
        conn.execute(
            "ALTER TABLE mail_circuit ADD COLUMN "
            "last_failure_at REAL NOT NULL DEFAULT 0")
    if "probe_until" not in columns:
        # Pre-half-open table (track CP): no probe
        # claimed.
        conn.execute(
            "ALTER TABLE mail_circuit ADD COLUMN "
            "probe_until REAL NOT NULL DEFAULT 0")
    return conn


def _circuit_state_persisted():
    """(open_until, probe_until) from the database,
    (0, 0) when no row exists, None when unavailable."""
    try:
        conn = _circuit_conn()
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM mail_circuit WHERE id = 1").fetchone()
            conn.commit()
            if not row:
                return (0.0, 0.0)
            return (row[0] or 0.0, row[1] or 0.0)
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _claim_probe_persisted():
    """Atomically claim the half-open probe slot after a
    pause expires. Returns the claim expiry, or None
    when another send already holds the probe."""
    now = time.time()
    claim_until = now + CIRCUIT_PROBE_SECONDS
    try:
        conn = _circuit_conn()
        if conn is None:
            return None
        try:
            cur = conn.execute(
                "UPDATE mail_circuit SET probe_until = ? "
                "WHERE id = 1 AND open_until > 0 "
                "AND open_until <= ? AND probe_until <= ?",
                (claim_until, now, now))
            conn.commit()
            return claim_until if cur.rowcount else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _release_probe(probe_claim):
    """Give back a probe claim this send took but did
    not use (cap stopped it, or a permanent recipient
    error proved the provider answered), exact-value
    so a successor claim is never cleared."""
    if not probe_claim:
        return
    if probe_claim[0] == "db":
        try:
            conn = _circuit_conn()
            if conn is not None:
                try:
                    conn.execute(
                        "UPDATE mail_circuit "
                        "SET probe_until = 0 WHERE id = 1 "
                        "AND probe_until = ?",
                        (probe_claim[1],))
                    conn.commit()
                finally:
                    conn.close()
        except sqlite3.Error:
            pass
    with _guard_lock:
        mirror = (probe_claim[2]
                  if len(probe_claim) > 2
                  else probe_claim[1])
        if _guard["probe_until"] == mirror:
            _guard["probe_until"] = 0.0


def _circuit_admit():
    """Reserve sending past the breaker. Returns
    (stop reason or None, probe claim or None); the
    claim binds the outcome to the breaker generation
    that admitted it, so a stale outcome cannot close
    or reopen a successor probe (track CP)."""
    now = time.monotonic()
    wall = time.time()
    state = _circuit_state_persisted()
    if state is not None:
        open_until, probe_until = state
        with _guard_lock:
            mirror_open = _guard["open_until"]
            mirror_probe = _guard["probe_until"]
            if open_until > wall:
                _guard["open_until"] = (
                    now + (open_until - wall))
            if probe_until > wall:
                _guard["probe_until"] = (
                    now + (probe_until - wall))
        if open_until > wall or (
                open_until == 0 and now < mirror_open):
            return ("circuit_open", None)
        if open_until > 0:
            if probe_until > wall or (
                    probe_until == 0
                    and now < mirror_probe):
                return ("circuit_open", None)
            claim = _claim_probe_persisted()
            if claim is None:
                return ("circuit_open", None)
            with _guard_lock:
                _guard["probe_until"] = (
                    now + CIRCUIT_PROBE_SECONDS)
                mirror = _guard["probe_until"]
            return (None, ("db", claim, mirror, open_until))
        if mirror_open > 0:
            # Expired pause exists only in the mirror
            # (database was down when it opened).
            if now < mirror_probe:
                return ("circuit_open", None)
            with _guard_lock:
                _guard["probe_until"] = (
                    now + CIRCUIT_PROBE_SECONDS)
                claim = _guard["probe_until"]
            return (None, ("mirror", claim, claim,
                           mirror_open))
        return (None, None)
    with _guard_lock:
        if now < _guard["open_until"]:
            return ("circuit_open", None)
        if _guard["open_until"] > 0:
            if now < _guard["probe_until"]:
                return ("circuit_open", None)
            _guard["probe_until"] = (
                now + CIRCUIT_PROBE_SECONDS)
            return (None, ("mirror", _guard["probe_until"],
                           _guard["probe_until"],
                           _guard["open_until"]))
    return (None, None)


def _circuit_blocked():
    """Peek for dispatch: True while paused or while a
    probe send is unresolved. An expired pause with no
    probe claimed does not block queueing; the worker
    claims the probe when it actually sends."""
    state = _circuit_state_persisted()
    wall = time.time()
    now = time.monotonic()
    if state is not None:
        open_until, probe_until = state
        if open_until > wall or probe_until > wall:
            return True
        if open_until > 0:
            with _guard_lock:
                return now < _guard["probe_until"]
    with _guard_lock:
        return (now < _guard["open_until"]
                or now < _guard["probe_until"])


def circuit_state():
    """Breaker state for the ops page (track CL).

    Returns {"open": bool, "resume": ISO UTC or None,
    "failures": int, "probe": bool,
    "probe_resume": ISO UTC or None}. Counts and times
    only, never
    recipients or provider details. Reads the persisted
    breaker first; the in-process mirror is the fallback
    when the database cannot be read.
    """
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                row = conn.execute(
                    "SELECT failures, open_until, "
                    "probe_until FROM mail_circuit "
                    "WHERE id = 1"
                ).fetchone()
                conn.commit()
            finally:
                conn.close()
            now = time.time()
            if row and row[1] > now:
                return {
                    "open": True,
                    "resume": datetime.datetime.fromtimestamp(
                        row[1],
                        datetime.timezone.utc).isoformat(),
                    "failures": row[0],
                    "probe": False, "probe_resume": None,
                }
            probe = bool(row and row[2] > now)
            return {
                "open": False, "resume": None,
                "failures": row[0] if row else 0,
                "probe": probe,
                "probe_resume": (
                    datetime.datetime.fromtimestamp(
                        row[2],
                        datetime.timezone.utc).isoformat()
                    if probe else None),
            }
    except sqlite3.Error:
        pass
    with _guard_lock:
        remaining = _guard["open_until"] - time.monotonic()
        probe_remaining = (
            _guard["probe_until"] - time.monotonic())
        failures = _guard["consecutive_failures"]
    if remaining > 0:
        return {
            "open": True,
            "resume": (
                timeutil.utc_now()
                + datetime.timedelta(
                    seconds=remaining)).isoformat(),
            "failures": failures,
            "probe": False, "probe_resume": None,
        }
    probe = probe_remaining > 0
    return {
        "open": False, "resume": None,
        "failures": failures, "probe": probe,
        "probe_resume": (
            (timeutil.utc_now()
             + datetime.timedelta(
                 seconds=probe_remaining)).isoformat()
            if probe else None),
    }


def reset_circuit(actor_user_id=None):
    """Operator reset of the mail breaker (track CL).

    Clears the persisted breaker and the in-process
    mirror so sending can resume once the provider
    problem is fixed, instead of waiting out the pause.
    The daily cap still stops volume, so a reset cannot
    run up a bill: failed attempts reserve cap allowance
    before the network call and are never refunded.
    Only an open breaker resets; a closed breaker's
    failure count decays on its own. Audited with the
    actor, whether the breaker was open, and the prior
    failure count and resume time, never any address
    or secret. Returns True when the breaker had been
    open.
    """
    state = circuit_state()
    # A running probe counts as open for reset: the
    # operator decision wins, and the late probe
    # outcome then belongs to a dead generation.
    was_open = state["open"] or state.get("probe")
    persisted = None
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if was_open:
                    # Only an open breaker resets. Clearing
                    # a closed breaker's failure count on
                    # demand would let repeated resets at
                    # four failures defeat the pause; the
                    # count decays on its own within the
                    # hour.
                    conn.execute(
                        "DELETE FROM mail_circuit "
                        "WHERE id = 1")
                # Same audit_log shape store.py writes;
                # the mailer owns its guard tables in the
                # app database, so the audit row lands in
                # the same transaction as the reset.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS audit_log ("
                    "id INTEGER PRIMARY KEY, "
                    "actor_user_id INTEGER, "
                    "workspace_id INTEGER, "
                    "dataset_id INTEGER, "
                    "event_type TEXT NOT NULL, "
                    "summary TEXT NOT NULL, "
                    "metadata_json TEXT NOT NULL, "
                    "created_at TEXT NOT NULL)")
                conn.execute(
                    "INSERT INTO audit_log (actor_user_id, "
                    "workspace_id, dataset_id, event_type, "
                    "summary, metadata_json, created_at) "
                    "VALUES (?, NULL, NULL, "
                    "'mail_circuit_reset', "
                    "'Operator reset the mail circuit "
                    "breaker', ?, ?)",
                    (actor_user_id,
                     json.dumps(
                         {"was_open": was_open,
                          "failures_before":
                              state["failures"],
                          "resume_before": state["resume"]},
                         sort_keys=True),
                     timeutil.utc_now().isoformat()))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except (sqlite3.Error, TypeError, ValueError) as exc:  # json.dumps inside try
        persisted = False
        logger.warning(
            "event=mail_circuit_reset_failed error_type=%s",
            type(exc).__name__)
    if was_open and persisted is not False:
        # Clear the mirror only after the reset and its
        # audit row commit, or when no database is
        # configured and the mirror is the only state.
        # If the transaction failed, the persisted
        # breaker is authoritative and still blocks.
        with _guard_lock:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
    logger.info(
        "event=mail_circuit_reset was_open=%s persisted=%s",
        was_open, persisted)
    return was_open


def _record_outcome(ok, count_failure=True, probe_claim=None):
    """Record a send outcome. Only provider failures count
    toward the breaker: a permanent recipient error (most
    4xx) must not pause all mail, and on a probe it
    releases the claim because the provider answered, so
    the next send probes again (track CP). A probe
    outcome closes or reopens only its own generation; a
    stale outcome cannot steal a successor probe."""
    if not ok and not count_failure:
        _release_probe(probe_claim)
        return
    opened = False
    persisted = False
    failures = None
    stale = False
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                now = time.time()
                row = conn.execute(
                    "SELECT failures, last_failure_at, "
                    "open_until, probe_until "
                    "FROM mail_circuit WHERE id = 1"
                ).fetchone()
                claim_matches = bool(
                    probe_claim and row and (
                        (probe_claim[0] == "db"
                         and row[3] == probe_claim[1])
                        or (probe_claim[0] == "mirror"
                            and not row[3])))
                if ok:
                    stale = bool(
                        row and not claim_matches
                        and (row[2] > now
                             or (row[2] > 0
                                 and row[3] > now)))
                    if not stale:
                        conn.execute(
                            "DELETE FROM mail_circuit "
                            "WHERE id = 1")
                elif row and row[2] > now:
                    # Already paused: an in-flight send
                    # failing now must not extend the
                    # pause or count toward reopening.
                    conn.execute(
                        "UPDATE mail_circuit SET "
                        "last_failure_at = ? WHERE id = 1",
                        (now,))
                    failures = 0
                elif row and row[2] > 0 and not claim_matches:
                    # Stale failure from an earlier
                    # generation: a successor probe owns
                    # the breaker now.
                    stale = True
                elif row and row[2] > 0:
                    # Probe failed: reopen a full pause
                    # instead of counting one failure and
                    # letting the next send straight
                    # through.
                    conn.execute(
                        "UPDATE mail_circuit SET "
                        "failures = 0, open_until = ?, "
                        "probe_until = 0, "
                        "last_failure_at = ? WHERE id = 1",
                        (now + CIRCUIT_OPEN_SECONDS, now))
                    opened = True
                else:
                    # Decay (track CL): only failures
                    # inside the last hour count as
                    # consecutive.
                    if row and row[1] and \
                            now - row[1] <= \
                            CIRCUIT_DECAY_SECONDS:
                        failures = row[0] + 1
                    else:
                        failures = 1
                    if failures >= CIRCUIT_FAILURES:
                        conn.execute(
                            "INSERT INTO mail_circuit "
                            "(id, failures, open_until, "
                            "last_failure_at, probe_until) "
                            "VALUES (1, 0, ?, ?, 0) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "failures = 0, "
                            "open_until = "
                            "excluded.open_until, "
                            "last_failure_at = "
                            "excluded.last_failure_at, "
                            "probe_until = 0",
                            (now + CIRCUIT_OPEN_SECONDS,
                             now))
                        opened = True
                    else:
                        conn.execute(
                            "INSERT INTO mail_circuit "
                            "(id, failures, open_until, "
                            "last_failure_at, probe_until) "
                            "VALUES (1, ?, 0, ?, 0) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "failures = excluded.failures, "
                            "open_until = 0, "
                            "last_failure_at = "
                            "excluded.last_failure_at, "
                            "probe_until = 0",
                            (failures, now))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=mail_circuit_persist_failed error_type=%s",
            type(exc).__name__)
    with _guard_lock:
        # Mirror every outcome in-process so a later
        # database read failure falls back to real
        # state, not a reset. A stale outcome mirrors
        # nothing: the successor generation stands.
        if stale:
            pass
        elif ok:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
        elif opened:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = (
                time.monotonic() + CIRCUIT_OPEN_SECONDS)
            _guard["last_failure_at"] = time.monotonic()
            _guard["probe_until"] = 0.0
        elif failures is not None:
            _guard["consecutive_failures"] = failures
            _guard["last_failure_at"] = time.monotonic()
            if probe_claim:
                _guard["probe_until"] = 0.0
        elif not persisted:
            now_mono = time.monotonic()
            if _guard["open_until"] > now_mono:
                _guard["last_failure_at"] = now_mono
            elif _guard["open_until"] > 0 and \
                    not probe_claim:
                pass  # stale mirror generation
            elif _guard["open_until"] > 0:
                _guard["open_until"] = (
                    now_mono + CIRCUIT_OPEN_SECONDS)
                _guard["consecutive_failures"] = 0
                _guard["probe_until"] = 0.0
                _guard["last_failure_at"] = now_mono
                opened = True
            else:
                last = _guard.get("last_failure_at", 0.0)
                if not last or now_mono - last > \
                        CIRCUIT_DECAY_SECONDS:
                    _guard["consecutive_failures"] = 0
                _guard["consecutive_failures"] += 1
                _guard["last_failure_at"] = now_mono
                if _guard["consecutive_failures"] >= \
                        CIRCUIT_FAILURES:
                    _guard["open_until"] = (
                        now_mono + CIRCUIT_OPEN_SECONDS)
                    _guard["consecutive_failures"] = 0
                    opened = True
    if opened:
        logger.warning(
            "event=mail_circuit_open seconds=%s",
            CIRCUIT_OPEN_SECONDS,
        )
