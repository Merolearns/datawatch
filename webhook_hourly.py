"""Webhook hourly caps and backfill bookkeeping.

Extracted verbatim from webhook_guards.py (track GT).
webhook_guards re-exports every name here, so existing
callers are unchanged. Patch targets for tests are this
module, where the code now lives: the hourly caps and
_hourly_guard_conn in particular.
"""

import datetime
import hashlib
import logging
import sqlite3
import threading
import time

import dbconn

logger = logging.getLogger("webhook_guards")

# Hidden-cost guard (track CF): alert webhooks are outbound
# work a runaway alert loop could multiply. Hard hourly
# caps stop dispatch per dataset, per host, and across the
# app. Hourly cap state persists in the app database
# (track CL) so a restart cannot refill the hourly budget;
# the in-process copies are only a fallback when the
# database cannot be read, and are keyed by database path
# so test databases stay isolated.
WEBHOOK_DATASET_HOURLY_CAP = 120
WEBHOOK_GLOBAL_HOURLY_CAP = 600
WEBHOOK_HOST_HOURLY_CAP = 120
# Shared with the circuit breaker in webhook_guards: one
# lock guards both the hourly counters and the breaker
# mirror state, exactly as before the split.
_webhook_guard_lock = threading.Lock()
_webhook_hits = {}
_webhook_global_hits = {}
_webhook_host_hits = {}
# Admissions granted by the in-process fallback during a
# database outage, waiting to be backfilled into the
# persisted hourly guard on recovery (track CN):
# db path -> [(dataset_id, host, wall time)].
_webhook_pending_backfill = {}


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


def _hourly_scopes(dataset_id, host):
    """(scope, key, cap, stop reason) rows one dispatch
    counts against. The host key is hashed: the guard table
    must not become a list of customer webhook hosts."""

    scopes = [
        ("dataset", str(dataset_id),
         WEBHOOK_DATASET_HOURLY_CAP, "dataset_capped"),
    ]
    if host:
        scopes.append((
            "host",
            hashlib.sha256(host.encode("utf-8")).hexdigest()[:32],
            WEBHOOK_HOST_HOURLY_CAP, "host_capped"))
    scopes.append((
        "global", "", WEBHOOK_GLOBAL_HOURLY_CAP,
        "global_capped"))
    return scopes


def _hourly_reserve_persisted(db_path, dataset_id, host):
    """Reserve one dispatch against the hourly caps in the
    app database, so a restart cannot refill the budget.
    Returns None when reserved, the stop reason when
    capped, or False when the database cannot be used
    (caller falls back to the in-process counters).
    Admissions made through the fallback during a
    database outage are backfilled here on recovery
    (track CN) before counting, so the persisted caps
    include them; the
    pending list is only cleared once the backfill
    commits, in its own transaction before counting, so
    even a capped dispatch leaves the persisted counts
    truthful. The transactions are short and never span
    network I/O."""
    now = time.time()
    scopes = _hourly_scopes(dataset_id, host)
    with _webhook_guard_lock:
        # Claim the pending rows atomically: concurrent
        # reserves on other threads must not backfill the
        # same admissions twice. They are restored if the
        # backfill transaction fails.
        pending = _webhook_pending_backfill.pop(
            str(db_path), [])
    backfilled = False
    try:
        conn = _hourly_guard_conn(db_path)
        try:
            if pending:
                conn.execute("BEGIN IMMEDIATE")
                # Durable dedup (track CY review): if
                # this exact pending batch already
                # landed (ambiguous commit, caller saw
                # failure and restored the rows), do not
                # write or count it twice.
                _ensure_backfill_meta(conn)
                import hashlib as _hashlib
                fingerprint = _hashlib.sha256(
                    repr(sorted(
                        (str(d), h, repr(t))
                        for d, h, t in pending)
                    ).encode("utf-8")).hexdigest()
                row = conn.execute(
                    "SELECT batch_fingerprint FROM "
                    "webhook_backfill_meta WHERE id = 1"
                ).fetchone()
                if row and row[0] == fingerprint:
                    conn.commit()
                    backfilled = True
                    pending = []
                written = 0
                expired = 0
                for p_dataset, p_host, p_ts in pending:
                    if p_ts <= now - 3600:
                        expired += 1
                        continue
                    written += 1
                    for scope, guard_key, _cap, _r in \
                            _hourly_scopes(
                                p_dataset, p_host):
                        conn.execute(
                            "INSERT INTO "
                            "webhook_hourly_guard "
                            "(scope, guard_key, ts) "
                            "VALUES (?, ?, ?)",
                            (scope, guard_key, p_ts))
                if written:
                    # Last backfill note for the ops page
                    # (track CP), same transaction so the
                    # note never claims a backfill that
                    # did not land. Count and time only.
                    _ensure_backfill_meta(conn)
                    # Backfill history (track CR): last
                    # ten events, same transaction, so the
                    # ops page can show more than the most
                    # recent recovery. Count and time only.
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS "
                        "webhook_backfill_history ("
                        "id INTEGER PRIMARY KEY "
                        "AUTOINCREMENT, "
                        "admissions INTEGER NOT NULL, "
                        "backfilled_at REAL NOT NULL, "
                        "expired INTEGER NOT NULL "
                        "DEFAULT 0)")
                    conn.execute(
                        "INSERT INTO "
                        "webhook_backfill_history "
                        "(admissions, backfilled_at, "
                        "expired) VALUES (?, ?, ?)",
                        (written, now, expired))
                    conn.execute(
                        "DELETE FROM "
                        "webhook_backfill_history WHERE id "
                        "NOT IN (SELECT id FROM "
                        "webhook_backfill_history "
                        "ORDER BY id DESC LIMIT 10)")
                    conn.execute(
                        "INSERT INTO webhook_backfill_meta "
                        "(id, admissions, backfilled_at, "
                        "expired, total_events, "
                        "total_admissions, "
                        "batch_fingerprint) "
                        "VALUES (1, ?, ?, ?, 1, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET "
                        "admissions = excluded.admissions, "
                        "backfilled_at = "
                        "excluded.backfilled_at, "
                        "expired = excluded.expired, "
                        "total_events = "
                        "webhook_backfill_meta.total_events "
                        "+ 1, "
                        "total_admissions = "
                        "webhook_backfill_meta."
                        "total_admissions + "
                        "excluded.admissions, "
                        "batch_fingerprint = "
                        "excluded.batch_fingerprint",
                        (written, now, expired, written,
                         fingerprint))
                conn.commit()
                # Backfill landed: drop exactly the rows
                # written, keeping any appended while it
                # ran.
                backfilled = True
                logger.warning(
                    "event=webhook_hourly_backfill "
                    "admissions=%s", written)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM webhook_hourly_guard "
                "WHERE ts <= ?", (now - 3600,))
            for scope, guard_key, cap, reason in scopes:
                row = conn.execute(
                    "SELECT COUNT(*) FROM "
                    "webhook_hourly_guard WHERE scope = ? "
                    "AND guard_key = ? AND ts > ?",
                    (scope, guard_key, now - 3600)).fetchone()
                if row[0] >= cap:
                    conn.rollback()
                    return reason
            for scope, guard_key, _cap, _reason in scopes:
                conn.execute(
                    "INSERT INTO webhook_hourly_guard "
                    "(scope, guard_key, ts) VALUES (?, ?, ?)",
                    (scope, guard_key, now))
            conn.commit()
            return None
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        if pending and not backfilled:
            # Backfill did not land: restore the claimed
            # rows ahead of any appended meanwhile, so a
            # later reserve retries them exactly once.
            with _webhook_guard_lock:
                queue = _webhook_pending_backfill.setdefault(
                    str(db_path), [])
                queue[:0] = pending
        logger.warning(
            "event=webhook_hourly_persist_failed "
            "error_type=%s", type(exc).__name__)
        return False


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
