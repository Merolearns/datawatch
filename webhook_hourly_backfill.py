"""Webhook hourly pending-admissions backfill.

Extracted verbatim from webhook_hourly.py (track RN).
webhook_hourly re-exports _backfill_pending, so existing
callers are unchanged. The resident reserve path calls
this function through this module object and passes its
own _hourly_scopes binding in at call time, so patches
on webhook_hourly._hourly_scopes still govern the
backfill, while patches on the backfill body belong
here. Patching the webhook_hourly._backfill_pending
re-export binding does not reach the reserve path.
"""

import hashlib
import logging

# The store leaf stays the canonical home of the guard
# connection and the backfill meta helper; the reserve
# path in webhook_hourly calls them through that module
# too, so patches there bite here exactly as before.
import webhook_hourly_store as _webhook_hourly_store_module

logger = logging.getLogger("webhook_guards")


def _backfill_pending(conn, pending, now, scopes_for):
    """Write claimed fallback admissions into the
    persisted hourly guard on conn, in its own
    transaction before counting. Returns (backfilled,
    pending): backfilled is True once the backfill
    transaction has committed; pending is the remaining
    list, emptied when the durable dedup shows this exact
    batch already landed (ambiguous commit, caller saw
    failure and restored the rows), so it is never
    written or counted twice. The caller restores the
    returned pending rows only when an exception escapes
    before backfilled is set. Count and time only: the
    history and meta rows never carry a dataset id or a
    host."""
    conn.execute("BEGIN IMMEDIATE")
    # Durable dedup (track CY review): if
    # this exact pending batch already
    # landed (ambiguous commit, caller saw
    # failure and restored the rows), do not
    # write or count it twice.
    _webhook_hourly_store_module._ensure_backfill_meta(conn)
    fingerprint = hashlib.sha256(
        repr(sorted(
            (str(d), h, repr(t))
            for d, h, t in pending)
        ).encode("utf-8")).hexdigest()
    row = conn.execute(
        "SELECT batch_fingerprint FROM "
        "webhook_backfill_meta WHERE id = 1"
    ).fetchone()
    backfilled = False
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
                scopes_for(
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
        _webhook_hourly_store_module._ensure_backfill_meta(conn)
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
    return backfilled, pending
