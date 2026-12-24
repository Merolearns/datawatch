"""Webhook hourly caps and backfill bookkeeping.

Extracted verbatim from webhook_guards.py (track GT).
webhook_guards re-exports every name here, so existing
callers are unchanged. Patch targets for tests are this
module for the hourly caps; the guard storage and
backfill reads live in webhook_hourly_store (track KY),
re-exported here, and patches belong there. The
pending-admissions backfill transaction lives in
webhook_hourly_backfill (track RN), re-exported here;
the reserve path below calls it through that module and
passes this module's _hourly_scopes binding in, so cap
and scope patches here still govern it.
"""

import hashlib
import logging
import threading
import time

# Track KY webhook hourly split: guard storage and
# backfill reads live in a leaf module; re-exported here
# so every existing caller is unchanged. The reserve
# path below calls them through the leaf module, so
# patches there bite.
import webhook_hourly_store as _webhook_hourly_store_module

# Track RN webhook hourly split: the pending-admissions
# backfill transaction lives in a leaf module;
# re-exported here so every existing caller is
# unchanged. The reserve path below calls it through
# the leaf module, so patches there bite.
import webhook_hourly_backfill as _webhook_hourly_backfill_module

_backfill_pending = (
    _webhook_hourly_backfill_module._backfill_pending)

_hourly_guard_conn = (
    _webhook_hourly_store_module._hourly_guard_conn)
_ensure_backfill_meta = (
    _webhook_hourly_store_module._ensure_backfill_meta)
last_webhook_backfill = (
    _webhook_hourly_store_module.last_webhook_backfill)
webhook_backfill_history = (
    _webhook_hourly_store_module.webhook_backfill_history)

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
        conn = _webhook_hourly_store_module._hourly_guard_conn(db_path)
        try:
            if pending:
                backfilled, pending = (
                    _webhook_hourly_backfill_module
                    ._backfill_pending(
                        conn, pending, now, _hourly_scopes))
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
