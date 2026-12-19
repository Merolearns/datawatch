"""Mail daily cap configuration and usage reads (track LU).

Extracted verbatim from mail_caps.py: the hard daily send cap
(env configuration with a fail-safe default) and the usage reads
behind the ops page warning (today's attempts and the per-pool
split). mail_caps re-exports every name here, and mailer
re-exports them from mail_caps, so callers are unchanged.
Patch mail_usage (not mail_caps or mailer) for moved behavior:
leaf-internal calls such as usage reading daily_cap resolve in
this module.
"""

import os
import sqlite3

import dbconn
import timeutil
from mail_circuit import _guard, _guard_db_path, _guard_lock

DEFAULT_DAILY_CAP = 100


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
