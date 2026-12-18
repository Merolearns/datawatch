"""Webhook circuit breaker persisted state and probe claim.

Extracted verbatim from webhook_breaker.py (track IY).
webhook_breaker re-exports every name here, so existing
callers are unchanged. Patch targets for tests are this
module, where the code now lives: _circuit_conn and
WEBHOOK_CIRCUIT_PROBE_SECONDS in particular. The outcome,
resume, and reset code in webhook_breaker calls
_circuit_conn through its re-export binding, so patch
webhook_breaker._circuit_conn for those paths. The
shared guard lock comes from webhook_hourly, so breaker
mirror state and hourly counters stay under one lock.
"""

import sqlite3
import time

import dbconn
from webhook_hourly import _webhook_guard_lock


# Half-open probe (track CN): when a pause expires, one
# probe delivery is admitted to prove the endpoint again;
# other alerts drop until the probe resolves. A probe
# that never resolves releases its claim after this long
# so a crash cannot wedge the breaker half-open forever.
WEBHOOK_CIRCUIT_PROBE_SECONDS = 60
_webhook_probe_until = {}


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
