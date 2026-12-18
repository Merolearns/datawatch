"""Webhook delivery log, email tokens, and timezone.

Extracted from store.py (track FK); store re-exports every name here
so existing callers are unchanged. This module is canonical for
patching the constants below. Dataset tags moved to
dataset_tags.py (track HR) and are re-exported at the bottom.
Account email and tokens moved to email_tokens.py (track IL)
and are re-exported at the bottom; patch email_tokens for
the moved names and constants.
"""

from datetime import datetime, timedelta, timezone

import export_caps as _export_caps_module
import dbconn
import timeutil

_utc_now = timeutil.utc_now_iso
_connect = dbconn.connect
_add_column_if_missing = dbconn.add_column_if_missing




# --- Webhook delivery log (track J) ---
#
# One row per webhook delivery attempt outcome so the owner can see
# whether alerts actually arrived. The log never stores the webhook
# URL or the payload body: dataset, alert id (or test flag), outcome,
# HTTP status or error class, attempt count, timestamp. Bounded:
# newest WEBHOOK_LOG_KEEP_PER_DATASET rows per dataset and nothing
# older than WEBHOOK_LOG_MAX_AGE_DAYS, pruned on every insert.

WEBHOOK_LOG_MAX_AGE_DAYS = 90

# Exact daily counters (track CK). The delivery log keeps only the
# newest 50 rows per dataset, so counts read from it undercount a
# busy dataset. These counters increment in the same transaction
# that logs each outcome, one row per dataset, UTC day, and kind:
# a drop reason below, or attempted_failed for an alert that was
# sent and failed. Test sends never count. Counters are kept for
# 90 days and deleted with the dataset. Counting starts when the
# counter tables first appear in a database; drops from before
# that day are not in the counters, and the dataset page says so
# while the counting start is inside the shown window.
WEBHOOK_COUNTER_RETENTION_DAYS = 90
WEBHOOK_ATTEMPTED_FAILED = "attempted_failed"
# Recovery test (half-open probe) outcomes (track CP):
# counted beside attempted_failed, never instead of it,
# so a failed probe is in both totals and the page
# wording says so.
WEBHOOK_PROBE_DELIVERED = "probe_delivered"
WEBHOOK_PROBE_FAILED = "probe_failed"

# Stop reasons recorded with zero attempts: the alert was
# dropped before any network send, not attempted and failed.
WEBHOOK_DROP_REASONS = (
    "circuit_open",
    "circuit_probe",
    "dataset_capped",
    "host_capped",
    "global_capped",
    "queue_full",
)


def _counter_cutoff_day(today=None):
    today = today or timeutil.utc_now().date()
    return (
        today - timedelta(days=WEBHOOK_COUNTER_RETENTION_DAYS)
    ).isoformat()


def _init_webhook_log(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS webhook_deliveries (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            alert_id INTEGER,
            is_test INTEGER NOT NULL DEFAULT 0,
            is_probe INTEGER NOT NULL DEFAULT 0,
            outcome TEXT NOT NULL,
            http_status INTEGER,
            error_type TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_dataset
            ON webhook_deliveries (dataset_id, id);
        CREATE TABLE IF NOT EXISTS webhook_delivery_counters (
            dataset_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            kind TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (dataset_id, day, kind)
        );
        CREATE TABLE IF NOT EXISTS webhook_counter_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            counting_since TEXT NOT NULL
        );
        """
    )
    # Pre-probe-label table (track CP): existing rows
    # were not marked, so they read as plain alerts.
    _add_column_if_missing(
        conn, "webhook_deliveries", "is_probe",
        "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "INSERT OR IGNORE INTO webhook_counter_meta"
        " (id, counting_since) VALUES (1, ?)",
        (timeutil.utc_now().date().isoformat(),),
    )
    conn.execute(
        "DELETE FROM webhook_delivery_counters WHERE day < ?",
        (_counter_cutoff_day(),),
    )


def _init_user_timezone(conn):
    # Owner timezone (track CK): an IANA name such as
    # America/Los_Angeles, or NULL for UTC-only display.
    _add_column_if_missing(conn, "users", "timezone", "TEXT")


def valid_timezone_name(name):
    """True for a real IANA timezone name, checked with zoneinfo."""
    if not name or len(name) > 64:
        return False
    from zoneinfo import available_timezones

    return name in available_timezones()


def set_user_timezone(db_path, user_id, name):
    """Set or clear (name=None or blank) the owner's timezone.

    Raises ValueError for a name zoneinfo does not know, so a
    typo is reported instead of silently showing UTC.
    """
    name = (name or "").strip() or None
    if name is not None and not valid_timezone_name(name):
        raise ValueError("unknown timezone")
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET timezone = ? WHERE id = ?",
            (name, user_id),
        )
    return name


def format_timestamp_in_timezone(iso_utc, name):
    """'YYYY-MM-DD HH:MM' for an ISO UTC time in the named zone.

    Returns None when the zone is unset or unknown, so callers
    fall back to stating UTC.
    """
    if not iso_utc or not valid_timezone_name(name or ""):
        return None
    from zoneinfo import ZoneInfo

    try:
        moment = datetime.fromisoformat(iso_utc)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(name)).strftime(
        "%Y-%m-%d %H:%M")


def _counter_kinds(is_test, outcome, error_type, attempts,
                   is_probe=False):
    """Counter kinds for one logged outcome (possibly none).

    A failed recovery test counts as probe_failed and as
    attempted_failed: it was sent and failed, and it was
    the probe. Test sends never count.
    """
    if is_test:
        return []
    kinds = []
    if is_probe and attempts and attempts > 0:
        kinds.append(
            WEBHOOK_PROBE_DELIVERED
            if outcome == "delivered"
            else WEBHOOK_PROBE_FAILED)
    if outcome != "failed":
        return kinds
    if attempts and attempts > 0:
        kinds.append(WEBHOOK_ATTEMPTED_FAILED)
    elif error_type in WEBHOOK_DROP_REASONS:
        kinds.append(error_type)
    return kinds


def record_webhook_delivery(
    db_path, dataset_id, alert_id, is_test, outcome,
    http_status=None, error_type=None, attempts=0,
    is_probe=False,
):
    """Append one delivery outcome and prune the log. Never raises into
    the alert path: callers treat logging as best-effort."""
    now = _utc_now()
    cutoff = (
        timeutil.utc_now() - timedelta(days=WEBHOOK_LOG_MAX_AGE_DAYS)
    ).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO webhook_deliveries (dataset_id, alert_id, is_test,"
            " is_probe, outcome, http_status, error_type, attempts,"
            " created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                alert_id,
                1 if is_test else 0,
                1 if is_probe else 0,
                outcome,
                http_status,
                error_type,
                attempts,
                now,
            ),
        )
        conn.execute(
            "DELETE FROM webhook_deliveries WHERE dataset_id = ?"
            " AND created_at < ?",
            (dataset_id, cutoff),
        )
        conn.execute(
            "DELETE FROM webhook_deliveries WHERE dataset_id = ? AND id NOT IN"
            " (SELECT id FROM webhook_deliveries WHERE dataset_id = ?"
            "  ORDER BY id DESC LIMIT ?)",
            (dataset_id, dataset_id,
             _export_caps_module.WEBHOOK_LOG_KEEP_PER_DATASET),
        )
        # Exact counter, same transaction as the log row, so a
        # drop or attempted failure is counted even after its
        # log row is pruned past the newest 50 (track CK).
        for kind in _counter_kinds(
                is_test, outcome, error_type, attempts,
                is_probe=is_probe):
            conn.execute(
                "INSERT INTO webhook_delivery_counters"
                " (dataset_id, day, kind, count) VALUES (?, ?, ?, 1)"
                " ON CONFLICT(dataset_id, day, kind)"
                " DO UPDATE SET count = count + 1",
                (dataset_id, now[:10], kind),
            )
        conn.execute(
            "DELETE FROM webhook_delivery_counters"
            " WHERE dataset_id = ? AND day < ?",
            (dataset_id, _counter_cutoff_day()),
        )


def list_webhook_deliveries(db_path, dataset_id, limit=10):
    """Newest first delivery outcomes for the dataset page."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, alert_id, is_test, is_probe, outcome,"
            " http_status, error_type,"
            " attempts, created_at FROM webhook_deliveries"
            " WHERE dataset_id = ? ORDER BY id DESC LIMIT ?",
            (dataset_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def webhook_delivery_summary(db_path, dataset_id, days=7):
    """Exact dropped and attempted-failed counts for the window.

    The window is the last `days` UTC calendar days, today
    included, summed from the daily counters, so the counts stay
    exact no matter how far the 50-row delivery log has rolled.
    Returns {"dropped": {reason: count}, "attempted_failed": int,
    "window_start": "YYYY-MM-DD", "counting_since": "YYYY-MM-DD"
    or None}. Drops before counting_since are not in the
    counters; callers disclose that while it falls inside the
    window. Test sends and delivered alerts never count, and
    attempted failures are never part of the dropped total.
    """
    today = timeutil.utc_now().date()
    window_start = today - timedelta(days=max(days, 1) - 1)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT kind, SUM(count) AS n"
            " FROM webhook_delivery_counters"
            " WHERE dataset_id = ? AND day >= ? AND day <= ?"
            " GROUP BY kind",
            (dataset_id, window_start.isoformat(),
             today.isoformat()),
        ).fetchall()
        meta = conn.execute(
            "SELECT counting_since FROM webhook_counter_meta"
            " WHERE id = 1"
        ).fetchone()
    dropped = {}
    attempted_failed = 0
    probe_delivered = 0
    probe_failed = 0
    for row in rows:
        if row["kind"] == WEBHOOK_ATTEMPTED_FAILED:
            attempted_failed = row["n"]
        elif row["kind"] == WEBHOOK_PROBE_DELIVERED:
            probe_delivered = row["n"]
        elif row["kind"] == WEBHOOK_PROBE_FAILED:
            probe_failed = row["n"]
        elif row["kind"] in WEBHOOK_DROP_REASONS:
            dropped[row["kind"]] = row["n"]
    return {
        "dropped": dropped,
        "attempted_failed": attempted_failed,
        "probe_delivered": probe_delivered,
        "probe_failed": probe_failed,
        "window_start": window_start.isoformat(),
        "counting_since": meta["counting_since"] if meta else None,
    }


def webhook_dropped_counts(db_path, dataset_id, days=7):
    """Dropped alert counts by stop reason over the last days.

    Exact daily-counter totals (track CK); see
    webhook_delivery_summary for the window definition.
    """
    return webhook_delivery_summary(
        db_path, dataset_id, days=days)["dropped"]




# Account email and tokens live in email_tokens.py (track IL);
# re-exported here so store and other callers are unchanged.
# Patch email_tokens for the moved names and constants.
from email_tokens import (  # noqa: E402,F401
    EMAIL_TOKEN_MAX_PER_HOUR,
    EMAIL_TOKEN_TTL_SECONDS,
    _init_email,
    claim_alert_email,
    consume_email_token,
    create_email_token,
    get_alert_email_target,
    get_user_by_email,
    invalidate_email_tokens,
    mark_email_verified,
    peek_email_token,
    release_alert_email,
    set_user_email,
)

# Dataset tags live in dataset_tags.py (track HR); re-exported
# here so store and other callers are unchanged. Patch
# dataset_tags for the moved names and constants.
from dataset_tags import (  # noqa: E402,F401
    MAX_TAG_LENGTH,
    MAX_TAGS_PER_DATASET,
    _init_tags,
    add_dataset_tags,
    list_dataset_tags,
    normalize_tag,
    remove_dataset_tag,
)
