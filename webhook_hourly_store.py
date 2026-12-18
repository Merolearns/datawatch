"""Webhook hourly guard storage and backfill reads.

Extracted verbatim from webhook_hourly.py (track KY).
webhook_hourly re-exports every name here, so existing
callers are unchanged. Patch targets for tests are this
module, where the code now lives: _hourly_guard_conn in
particular, which the resident reserve path also calls
through this module.
"""

import datetime
import sqlite3

import dbconn


def _hourly_guard_conn(db_path):

    conn = dbconn.connect(str(db_path), rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS webhook_hourly_guard ("
        "scope TEXT NOT NULL, "
        "guard_key TEXT NOT NULL, "
        "ts REAL NOT NULL)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "idx_webhook_hourly_guard "
        "ON webhook_hourly_guard (scope, guard_key, ts)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "idx_webhook_hourly_guard_ts "
        "ON webhook_hourly_guard (ts)")
    return conn

def _ensure_backfill_meta(conn):
    """Create/migrate webhook_backfill_meta (tracks CP, CY).

    Lifetime totals (track CY) count every backfill event
    and admission ever written back, so pruning the
    history to the last ten never loses the total. Rows
    recorded before the totals existed are seeded from
    the surviving history, the best record available;
    events already pruned before this migration cannot
    be recovered and are not invented."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "webhook_backfill_meta ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "admissions INTEGER NOT NULL, "
        "backfilled_at REAL NOT NULL, "
        "expired INTEGER NOT NULL DEFAULT 0, "
        "total_events INTEGER NOT NULL DEFAULT 0, "
        "total_admissions INTEGER NOT NULL DEFAULT 0, "
        "batch_fingerprint TEXT NOT NULL DEFAULT '')")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(webhook_backfill_meta)")}
    added = False
    for column in ("expired", "total_events",
                   "total_admissions"):
        if column not in columns:
            conn.execute(
                "ALTER TABLE webhook_backfill_meta "
                "ADD COLUMN " + column + " INTEGER "
                "NOT NULL DEFAULT 0")
            added = True
    if "batch_fingerprint" not in columns:
        conn.execute(
            "ALTER TABLE webhook_backfill_meta "
            "ADD COLUMN batch_fingerprint TEXT "
            "NOT NULL DEFAULT ''")
    if added:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS "
            "webhook_backfill_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "admissions INTEGER NOT NULL, "
            "backfilled_at REAL NOT NULL, "
            "expired INTEGER NOT NULL DEFAULT 0)")
        conn.execute(
            "UPDATE webhook_backfill_meta SET "
            "total_events = MAX(1, (SELECT COUNT(*) "
            "FROM webhook_backfill_history)), "
            "total_admissions = MAX(admissions, "
            "(SELECT COALESCE(SUM(admissions), 0) "
            "FROM webhook_backfill_history)) "
            "WHERE id = 1 AND total_events = 0")

def last_webhook_backfill(db_path):
    """(admissions, ISO UTC time, expired excluded,
    lifetime events, lifetime admissions) of the last
    hourly-cap
    backfill, or None when none is recorded (track CP).
    Persisted with the backfill itself, so the ops page
    note survives a restart; count and time only."""
    try:
        conn = _hourly_guard_conn(db_path)
        try:
            _ensure_backfill_meta(conn)
            row = conn.execute(
                "SELECT admissions, backfilled_at, "
                "expired, total_events, "
                "total_admissions "
                "FROM webhook_backfill_meta "
                "WHERE id = 1"
            ).fetchone()
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not row:
        return None
    import datetime

    return (row[0], datetime.datetime.fromtimestamp(
        row[1], datetime.timezone.utc).isoformat(),
        row[2] or 0, row[3] or 0, row[4] or 0)

def webhook_backfill_history(db_path, limit=10):
    """Last backfill events, newest first (track CR):
    list of (admissions, ISO UTC time, expired excluded),
    at most ten. Persisted with each backfill; count and
    time only. Empty when none recorded."""
    limit = max(1, min(int(limit), 10))
    try:
        conn = _hourly_guard_conn(db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS "
                "webhook_backfill_history ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "admissions INTEGER NOT NULL, "
                "backfilled_at REAL NOT NULL, "
                "expired INTEGER NOT NULL DEFAULT 0)")
            rows = conn.execute(
                "SELECT admissions, backfilled_at, "
                "expired FROM webhook_backfill_history "
                "ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [
        (row[0], datetime.datetime.fromtimestamp(
            row[1], datetime.timezone.utc).isoformat(),
         row[2] or 0)
        for row in rows]
