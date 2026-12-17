"""Webhook delivery log, email tokens, timezone, and dataset tags.

Extracted from store.py (track FK); store re-exports every name here
so existing callers are unchanged. This module is canonical for
patching the constants below.
"""

import unicodedata
from datetime import datetime, timedelta, timezone

import account_export as _account_export_module
import acks as _acks_module
import audit as _audit_module
import dbconn
import secret_tokens as _secret_tokens_module
import timeutil

_utc_now = timeutil.utc_now_iso
_connect = dbconn.connect
_audit = _audit_module._audit
_add_column_if_missing = dbconn.add_column_if_missing
_owned_dataset = _acks_module._owned_dataset
_is_sample_contract_json = _acks_module._is_sample_contract_json
_token_key = _secret_tokens_module._token_key


# --- Email plumbing: optional address, verification, reset (track D) ---
#
# The address is optional and unverified until the owner proves control
# through a hashed, single-use, 30-minute token. Verification is
# value-locked: only password reset by email, email alerts, and any
# future email-in require it; nothing else is gated. Sending itself
# lives in mailer.py and stays off until a real transport is configured.

EMAIL_TOKEN_TTL_SECONDS = 30 * 60
EMAIL_TOKEN_MAX_PER_HOUR = 5


def _init_email(conn):
    _add_column_if_missing(conn, "users", "email", "TEXT")
    _add_column_if_missing(conn, "users", "email_verified_at", "TEXT")
    _add_column_if_missing(
        conn, "dataset_settings", "email_alerts", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(conn, "alerts", "email_claimed_at", "TEXT")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS email_tokens (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            purpose TEXT NOT NULL,
            email TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_email_tokens_user_purpose
            ON email_tokens (user_id, purpose, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email
            ON users (email) WHERE email IS NOT NULL;
        """
    )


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
             _account_export_module.WEBHOOK_LOG_KEEP_PER_DATASET),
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


def get_user_by_email(db_path, email):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version,"
            " session_epoch, measurement_source, is_admin, email,"
            " email_verified_at, timezone FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        return dict(row) if row else None


def set_user_email(db_path, user_id, email) -> None:
    """Set, change, or clear (email=None) the account address.

    Any change resets verification and invalidates outstanding tokens,
    so a token mailed to the old address can never verify or reset
    against the new one. Raises ValueError when another account holds
    the address.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if email and conn.execute(
            "SELECT 1 FROM users WHERE email = ? AND id != ?", (email, user_id)
        ).fetchone():
            raise ValueError("email already in use")
        conn.execute(
            "UPDATE users SET email = ?, email_verified_at = NULL WHERE id = ?",
            (email, user_id),
        )
        conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
        _audit(
            conn,
            "account_email_changed",
            "Account email changed",
            user_id,
            email_set=bool(email),
        )


def create_email_token(db_path, user_id, purpose, email, raw_token, now=None) -> bool:
    """Store a hashed single-use token. Returns False when the per-user,
    per-purpose hourly cap is hit, so token mail cannot be used to spam
    an inbox. Issuing a token invalidates earlier unused ones for the
    same purpose, so only the newest link works."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM email_tokens WHERE expires_at <= ?"
            " OR (used_at IS NOT NULL AND used_at <= ?)",
            (
                (now - timedelta(days=1)).isoformat(),
                (now - timedelta(days=1)).isoformat(),
            ),
        )
        recent = conn.execute(
            "SELECT COUNT(*) FROM email_tokens WHERE user_id = ?"
            " AND purpose = ? AND created_at > ?",
            (user_id, purpose, (now - timedelta(hours=1)).isoformat()),
        ).fetchone()[0]
        if recent >= EMAIL_TOKEN_MAX_PER_HOUR:
            return False
        conn.execute(
            "UPDATE email_tokens SET used_at = ? WHERE user_id = ?"
            " AND purpose = ? AND used_at IS NULL",
            (now.isoformat(), user_id, purpose),
        )
        conn.execute(
            "INSERT INTO email_tokens (user_id, purpose, email, token_hash,"
            " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                purpose,
                email,
                _token_key(raw_token),
                now.isoformat(),
                (now + timedelta(seconds=EMAIL_TOKEN_TTL_SECONDS)).isoformat(),
            ),
        )
        return True


def peek_email_token(db_path, raw_token, purpose, now=None):
    """The live token row for display, without consuming it. Link
    scanners that prefetch GET requests must not burn the token; only
    the confirming POST consumes it."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, user_id, purpose, email, expires_at FROM email_tokens"
            " WHERE token_hash = ? AND purpose = ? AND used_at IS NULL"
            " AND expires_at > ?",
            (_token_key(raw_token), purpose, now.isoformat()),
        ).fetchone()
        return dict(row) if row else None


def consume_email_token(db_path, raw_token, purpose, now=None):
    """Atomically mark the token used and return its row, or None when
    it is unknown, expired, already used, or for another purpose."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        row = conn.execute(
            "UPDATE email_tokens SET used_at = ? WHERE token_hash = ?"
            " AND purpose = ? AND used_at IS NULL AND expires_at > ?"
            " RETURNING id, user_id, purpose, email",
            (now.isoformat(), _token_key(raw_token), purpose, now.isoformat()),
        ).fetchone()
        return dict(row) if row else None


def invalidate_email_tokens(db_path, user_id, purpose=None) -> None:
    with _connect(db_path) as conn:
        if purpose:
            conn.execute(
                "DELETE FROM email_tokens WHERE user_id = ? AND purpose = ?",
                (user_id, purpose),
            )
        else:
            conn.execute(
                "DELETE FROM email_tokens WHERE user_id = ?", (user_id,)
            )


def mark_email_verified(db_path, user_id, email) -> bool:
    """Verify only if the address is still the one the token was mailed
    to. Returns False when the address changed in the meantime."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE users SET email_verified_at = ? WHERE id = ? AND email = ?",
            (_utc_now(), user_id, email),
        )
        if cur.rowcount:
            _audit(conn, "account_email_verified", "Account email verified", user_id)
        return cur.rowcount > 0


def claim_alert_email(db_path, alert_id) -> bool:
    """Claim the one email attempt for an alert. Exactly one caller
    wins, so re-dispatch can never send a duplicate; a failed send is
    best effort and is not retried, matching webhook delivery."""
    if not alert_id:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE alerts SET email_claimed_at = ?"
            " WHERE id = ? AND email_claimed_at IS NULL",
            (_utc_now(), alert_id),
        )
        return cur.rowcount > 0


def release_alert_email(db_path, alert_id) -> None:
    """Undo a claim when the send never got queued, so a later dispatch
    can retry instead of the alert losing its one attempt to a full
    queue."""
    if not alert_id:
        return
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE alerts SET email_claimed_at = NULL WHERE id = ?",
            (alert_id,),
        )


def get_alert_email_target(db_path, dataset_id):
    """The verified owner address for email alerts, or None unless the
    dataset opted in and the owner verified an address."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT u.email FROM datasets d"
            " JOIN users u ON u.id = d.user_id"
            " JOIN dataset_settings s ON s.dataset_id = d.id"
            " WHERE d.id = ? AND s.email_alerts = 1"
            " AND u.email IS NOT NULL AND u.email_verified_at IS NOT NULL",
            (dataset_id,),
        ).fetchone()
        return row["email"] if row else None


# --- Dataset tags (track M) ---
#
# Short owner labels for organizing datasets (one per client file is
# the agency pattern). Tags are normalized to a URL-safe form so the
# dashboard filter can carry them in the query string: casefolded,
# spaces and underscores become hyphens, only [a-z0-9-] survives.
# Bounded: at most MAX_TAGS_PER_DATASET per dataset, each at most
# MAX_TAG_LENGTH characters. Tags are owner metadata only: they never
# appear on share pages, and they delete with the dataset (and so
# with the account). The fictional sample dataset cannot be tagged.

MAX_TAGS_PER_DATASET = 10
MAX_TAG_LENGTH = 32


def _init_tags(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS dataset_tags (
            dataset_id INTEGER NOT NULL,
            tag TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (dataset_id, tag)
        );
        CREATE INDEX IF NOT EXISTS idx_dataset_tags_tag
            ON dataset_tags (tag, dataset_id);
        """
    )


def normalize_tag(raw):
    """Canonical tag form, or None when the input cannot be a tag.

    " Acme Corp " -> "acme-corp"; "Q1_2026" -> "q1-2026". Anything
    outside [a-z0-9-] after normalization, an empty result, a leading
    hyphen, or over MAX_TAG_LENGTH characters is invalid.
    """
    if not isinstance(raw, str):
        return None
    tag = unicodedata.normalize("NFKC", raw).strip().casefold()
    tag = tag.replace("_", "-")
    tag = "-".join(tag.split())
    while "--" in tag:
        tag = tag.replace("--", "-")
    tag = tag.strip("-")
    if not tag or len(tag) > MAX_TAG_LENGTH:
        return None
    if not tag[0].isascii() or not tag[0].isalnum():
        return None
    if any(not (ch.isascii() and (ch.isalnum() or ch == "-")) for ch in tag):
        return None
    return tag


def list_dataset_tags(db_path, dataset_id):
    with _connect(db_path) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT tag FROM dataset_tags WHERE dataset_id = ?"
                " ORDER BY tag",
                (dataset_id,),
            )
        ]


def add_dataset_tags(db_path, dataset_id, user_id, raw_tags):
    """Add tags atomically. Returns (tags, error).

    raw_tags is a list of unnormalized strings. Every tag is validated
    before anything is written: one invalid tag or a result over
    MAX_TAGS_PER_DATASET adds nothing and returns a plain error.
    Adding a tag the dataset already has is a no-op. Returns
    (None, None) when the dataset is not the caller's.
    """
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, None
        if _is_sample_contract_json(row["contract_json"]):
            return None, "The sample dataset cannot be tagged."
        normalized = []
        for raw in raw_tags:
            if isinstance(raw, str) and not raw.strip():
                continue
            tag = normalize_tag(raw)
            if tag is None:
                return None, (
                    "Tags use letters, numbers, and hyphens, up to "
                    f"{MAX_TAG_LENGTH} characters each. "
                    f"Check: {str(raw).strip()[:40]!r}"
                )
            if tag not in normalized:
                normalized.append(tag)
        if not normalized:
            return None, "Enter at least one tag."
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT tag FROM dataset_tags WHERE dataset_id = ?",
                (dataset_id,),
            )
        }
        if len(existing | set(normalized)) > MAX_TAGS_PER_DATASET:
            return None, (
                f"A dataset can have at most {MAX_TAGS_PER_DATASET} tags."
            )
        now = _utc_now()
        for tag in normalized:
            conn.execute(
                "INSERT OR IGNORE INTO dataset_tags"
                " (dataset_id, tag, created_at) VALUES (?, ?, ?)",
                (dataset_id, tag, now),
            )
        return sorted(existing | set(normalized)), None


def remove_dataset_tag(db_path, dataset_id, user_id, raw_tag) -> bool:
    """Owner only. True when a tag row was removed."""
    tag = normalize_tag(raw_tag)
    if tag is None:
        return False
    with _connect(db_path) as conn:
        if _owned_dataset(conn, dataset_id, user_id) is None:
            return False
        cur = conn.execute(
            "DELETE FROM dataset_tags WHERE dataset_id = ? AND tag = ?",
            (dataset_id, tag),
        )
        return cur.rowcount > 0
