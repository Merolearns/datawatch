"""Mail send caps, counters, and reserve guards (track HS).

Extracted verbatim from mailer.py: the hard daily send cap, alert
pool and per-recipient limits, persisted reserve in the app
database, usage reads for the ops page, and the send counters.
mailer re-exports every name here, so callers are unchanged.
Patch mail_caps (not mailer) for moved behavior: leaf-internal
calls such as _pools reading daily_cap resolve in this module.
The logger name stays "mailer" so log lines are unchanged.
"""

import datetime
import logging
import os
import sqlite3
import threading

import dbconn
import timeutil
from mail_circuit import (
    _circuit_admit,
    _circuit_blocked,
    _circuit_conn,
    _guard,
    _guard_db_path,
    _guard_lock,
    _release_probe,
)

logger = logging.getLogger("mailer")

DEFAULT_DAILY_CAP = 100


_counters = {"sent": 0, "failed": 0, "dropped": 0, "capped": 0,
             "circuit_open": 0}


_counters_lock = threading.Lock()


def counters():
    with _counters_lock:
        return dict(_counters)


def _count(name):
    with _counters_lock:
        _counters[name] += 1
        return _counters[name]


def daily_cap():
    """Hard daily send cap. Invalid values fall back to the free-tier
    default rather than to unlimited, so a typo cannot remove the
    spend stop."""
    raw = os.environ.get("DATAWATCH_MAIL_DAILY_CAP", "").strip()
    if not raw:
        return DEFAULT_DAILY_CAP
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_DAILY_CAP
    return max(0, min(value, 100000))


RECIPIENT_DAILY_CAP = 20


def _pools(kind):
    """(pool, pool cap) pairs one send counts against.

    Alert mail gets at most half the daily cap so an alert storm
    cannot lock out verification and reset mail. Every send also
    counts against the total cap.
    """
    cap = daily_cap()
    pools = [("total", cap)]
    if kind == "alert" and cap:
        pools.append(("alert", max(1, cap // 2)))
    return pools


def _persistent_reserve(pools, today, recipient=None):
    """Reserve in SQLite in the app database, so a restart or
    deploy cannot refill the daily budget. Returns True when
    reserved, False when capped, None when no database is
    configured or it cannot be used (caller falls back to the
    in-process counter, which still stops volume between
    restarts)."""
    db_path = _guard_db_path()
    if not db_path:
        return None
    try:

        conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mail_send_guard ("
                "day TEXT NOT NULL, pool TEXT NOT NULL, "
                "attempts INTEGER NOT NULL, "
                "PRIMARY KEY (day, pool))")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS "
                "mail_recipient_guard ("
                "day TEXT NOT NULL, recipient TEXT NOT NULL, "
                "attempts INTEGER NOT NULL, "
                "PRIMARY KEY (day, recipient))")
            for pool, cap in pools:
                row = conn.execute(
                    "SELECT attempts FROM mail_send_guard "
                    "WHERE day = ? AND pool = ?",
                    (today.isoformat(), pool)).fetchone()
                if (row[0] if row else 0) >= cap:
                    conn.rollback()
                    return False
            if recipient:
                row = conn.execute(
                    "SELECT attempts FROM mail_recipient_guard "
                    "WHERE day = ? AND recipient = ?",
                    (today.isoformat(), recipient)).fetchone()
                if (row[0] if row else 0) >= RECIPIENT_DAILY_CAP:
                    conn.rollback()
                    return False
            for pool, _cap in pools:
                conn.execute(
                    "INSERT INTO mail_send_guard (day, pool, attempts) "
                    "VALUES (?, ?, 1) ON CONFLICT(day, pool) "
                    "DO UPDATE SET attempts = attempts + 1",
                    (today.isoformat(), pool))
            if recipient:
                conn.execute(
                    "INSERT INTO mail_recipient_guard "
                    "(day, recipient, attempts) "
                    "VALUES (?, ?, 1) "
                    "ON CONFLICT(day, recipient) "
                    "DO UPDATE SET attempts = attempts + 1",
                    (today.isoformat(), recipient))
            cutoff = (
                today - datetime.timedelta(days=7)).isoformat()
            conn.execute(
                "DELETE FROM mail_send_guard WHERE day < ?",
                (cutoff,))
            conn.execute(
                "DELETE FROM mail_recipient_guard WHERE day < ?",
                (cutoff,))
            conn.commit()
            return True
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=mail_guard_persist_failed error_type=%s",
            type(exc).__name__)
        return None


def _guard_blocked(kind="mail"):
    """Reason sending is stopped right now, or None. Peek only: the
    attempt is reserved in send_now, so queued mail counts when a
    worker actually sends it."""
    if _circuit_blocked():
        return "circuit_open"
    with _guard_lock:
        today = timeutil.utc_now().date()
        if _guard["day"] == today:
            for pool, cap in _pools(kind):
                if _guard["pools"].get(pool, 0) >= cap:
                    return "capped"
    return None


def _reserve_send(to, kind):
    """Reserve one send. Returns (stop reason or None,
    probe claim or None). The probe claim is taken
    before the cap reserve and handed back if a cap
    stops this send, so a capped probe does not wedge
    the breaker until the claim expires (track CP)."""
    import hashlib

    recipient = hashlib.sha256(
        (to or "").strip().casefold().encode("utf-8")).hexdigest()[:16]
    # Cap peek before claiming the probe (track CP
    # review): a send already over the daily cap must
    # not claim and hand back the probe on every
    # attempt. The reserve below stays authoritative.
    with _guard_lock:
        today_peek = timeutil.utc_now().date()
        if _guard["day"] == today_peek:
            if _guard["recipients"].get(
                    recipient, 0) >= RECIPIENT_DAILY_CAP:
                return ("capped", None)
            for pool, cap in _pools(kind):
                if _guard["pools"].get(pool, 0) >= cap:
                    return ("capped", None)
        elif any(cap <= 0 for _pool, cap in _pools(kind)):
            return ("capped", None)
    blocked, probe_claim = _circuit_admit()
    if blocked:
        return (blocked, None)
    with _guard_lock:
        today = timeutil.utc_now().date()
        if _guard["day"] != today:
            _guard["day"] = today
            _guard["pools"] = {}
            _guard["recipients"] = {}
        pools = _pools(kind)
        persisted = _persistent_reserve(pools, today, recipient)
        capped = persisted is False
        if persisted is None:
            if _guard["recipients"].get(
                    recipient, 0) >= RECIPIENT_DAILY_CAP:
                capped = True
            for pool, cap in pools:
                if _guard["pools"].get(pool, 0) >= cap:
                    capped = True
        if not capped:
            for pool, _cap in pools:
                _guard["pools"][pool] = _guard["pools"].get(pool, 0) + 1
            _guard["recipients"][recipient] = (
                _guard["recipients"].get(recipient, 0) + 1)
    if capped:
        _release_probe(probe_claim)
        return ("capped", None)
    return (None, probe_claim)


def usage():
    """(attempts today, daily cap) for the ops page warning.

    Reads the persisted total when the app database is known, so
    the warning stays truthful across a restart.
    """
    today = timeutil.utc_now().date()
    db_path = _guard_db_path()
    if db_path:
        try:

            conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
            try:
                row = conn.execute(
                    "SELECT attempts FROM mail_send_guard "
                    "WHERE day = ? AND pool = 'total'",
                    (today.isoformat(),)).fetchone()
                return (row[0] if row else 0), daily_cap()
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    with _guard_lock:
        attempts = (
            _guard["pools"].get("total", 0)
            if _guard["day"] == today else 0)
        return attempts, daily_cap()


def pool_usage():
    """Today's mail cap usage split by pool, for the ops page.

    Returns {"alert": (used, cap), "other": (used, cap)}.
    Alert mail is capped at half the daily cap; other mail
    (verification, reset) counts against the full daily cap,
    so its used count is the total minus alert sends and its
    cap is the daily cap. Reads persisted counts when the
    app database is known, like usage().
    """
    cap = daily_cap()
    alert_cap = max(1, cap // 2) if cap else 0
    today = timeutil.utc_now().date()
    counts = None
    db_path = _guard_db_path()
    if db_path:
        try:

            conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
            try:
                rows = conn.execute(
                    "SELECT pool, attempts FROM mail_send_guard "
                    "WHERE day = ?",
                    (today.isoformat(),)).fetchall()
                counts = dict(rows)
            finally:
                conn.close()
        except sqlite3.Error:
            counts = None
    if counts is None:
        with _guard_lock:
            counts = (
                dict(_guard["pools"])
                if _guard["day"] == today else {})
    alert_used = counts.get("alert", 0)
    total_used = counts.get("total", 0)
    return {
        "alert": (alert_used, alert_cap),
        "other": (max(0, total_used - alert_used), cap),
    }


def _reset_send_guards():
    """Test hook: clear cap and circuit state between cases."""
    with _guard_lock:
        _guard.update(day=None, pools={}, recipients={},
                      consecutive_failures=0, open_until=0.0,
                      last_failure_at=0.0, probe_until=0.0)
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS mail_send_guard ("
                    "day TEXT NOT NULL, pool TEXT NOT NULL, "
                    "attempts INTEGER NOT NULL, "
                    "PRIMARY KEY (day, pool))")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS "
                    "mail_recipient_guard ("
                    "day TEXT NOT NULL, recipient TEXT NOT NULL, "
                    "attempts INTEGER NOT NULL, "
                    "PRIMARY KEY (day, recipient))")
                conn.execute("DELETE FROM mail_circuit")
                conn.execute(
                    "DELETE FROM mail_send_guard")
                conn.execute(
                    "DELETE FROM mail_recipient_guard")
                conn.commit()
            finally:
                conn.close()
    except sqlite3.Error:
        pass
