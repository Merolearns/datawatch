"""Mail send caps, counters, and reserve guards (track HS).

Extracted verbatim from mailer.py: the alert pool and
per-recipient limits, persisted reserve in the app database,
and the send counters.
mailer re-exports every name here, so callers are unchanged.
Patch mail_caps (not mailer) for moved behavior: leaf-internal
calls resolve in this module. The daily cap configuration and
the usage reads moved to mail_usage (track LU) and are
re-exported here.
The logger name stays "mailer" so log lines are unchanged.
The send counters moved to mail_send_counters (track QU)
and are re-exported here.
The persistent reserve moved to mail_reserve (track RR)
and is re-exported here; it reads RECIPIENT_DAILY_CAP
through this module at call time, so patching it here
still governs the reserve.
"""

import logging
import sqlite3

import timeutil
from mail_circuit import (
    _circuit_admit,
    _circuit_blocked,
    _circuit_conn,
    _guard,
    _guard_lock,
    _release_probe,
)

from mail_usage import (  # noqa: F401  (re-exported)
    DEFAULT_DAILY_CAP,
    daily_cap,
    pool_usage,
    usage,
)

logger = logging.getLogger("mailer")

from mail_send_counters import (  # noqa: F401  (re-exported)
    _count,
    _counters,
    _counters_lock,
    counters,
)

from mail_reserve import _persistent_reserve  # noqa: F401  (re-exported)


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
