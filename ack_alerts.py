"""Ack alert candidates, guard notice, and materiality (track FT).

Extracted verbatim from acks.py; acks re-exports every name here
so existing callers are unchanged. Patch them here, the
canonical module. Leaf module: imports ack_core, ack_matcher,
audit, timeutil, and the standard library only; never imports
acks or store.
"""

import audit as _audit_module
import timeutil
from ack_core import (
    MAX_ACK_MATERIALITY_PERCENT,
    NUMERIC_AGGREGATE_RULES,
    _connect,
    _decimal_or_none,
    _decimal_text,
    _is_sample_contract_json,
    _owned_dataset,
    _utc_now,
)
from ack_matcher import _ack_is_active

_audit = _audit_module._audit


_ACK_ALERT_MARKERS = {
    "expiring": "expiry_alerted_at",
    "expired": "expired_alerted_at",
    "reactivated": "reactivated_alerted_at",
}


def acknowledgement_alert_candidates(db_path):
    """Acknowledgements that may need an expiry or reactivation
    alert: not revoked, not consumed, with the dataset facts the
    scheduler needs to judge and route the alert. Sample datasets
    are excluded; their warnings are onboarding help."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name, d.user_id,"
            " d.workspace_id, d.contract_json,"
            " d.current_contract_version_id,"
            " v.created_at AS current_version_created_at,"
            " sc.enabled AS schedule_enabled,"
            " ds.source_url AS source_url,"
            " d.archived_at AS archived_at"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " LEFT JOIN contract_versions v"
            "   ON v.id = d.current_contract_version_id"
            " LEFT JOIN schedules sc ON sc.dataset_id = d.id"
            " LEFT JOIN dataset_settings ds"
            "   ON ds.dataset_id = d.id"
            " WHERE a.revoked_at IS NULL AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id"
        ).fetchall()
    return [
        dict(row)
        for row in rows
        if not _is_sample_contract_json(row["contract_json"])
    ]


def mark_acknowledgement_alerted(db_path, ack, kind, now=None):
    """Record that one lifecycle alert fired for an acknowledgement,
    exactly once per kind. Returns True when this call marked it.
    Expiry and reactivation are audit-logged (metadata only);
    the expiring-soon warning is an alert, not a state change,
    so it is not audited."""
    column = _ACK_ALERT_MARKERS[kind]
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE warning_acknowledgements SET {column} = ?"
            f" WHERE id = ? AND {column} IS NULL",
            (now_iso, ack["id"]),
        )
        if cur.rowcount == 0:
            return False
        if kind in ("expired", "reactivated"):
            _audit(
                conn,
                f"warning_acknowledgement_{kind}",
                "Warning acknowledgement "
                + (
                    "expired"
                    if kind == "expired"
                    else "reactivated by a contract change"
                ),
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def guard_notice_pending(db_path, user_id):
    """True while the one-time guard/digest numbers notice is
    still owed to this existing owner."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT guard_notice_pending FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return bool(row and row["guard_notice_pending"])


def dismiss_guard_notice(db_path, user_id):
    """Dismiss the one-time notice; audited, idempotent."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE users SET guard_notice_pending = 0,"
            " guard_notice_dismissed_at = ?"
            " WHERE id = ? AND guard_notice_pending = 1",
            (_utc_now(), user_id),
        )
        if cursor.rowcount:
            _audit(
                conn,
                "guard_numbers_notice_dismissed",
                "Guard numbers notice dismissed",
                user_id,
            )
        return bool(cursor.rowcount)


def set_acknowledgement_materiality(
    db_path, ack_id, dataset_id, user_id, percent, now=None
):
    """Set or clear (percent None or blank) one active numeric
    aggregate acknowledgement's materiality percentage. Owner
    only, audit-logged with the percentage the owner set.
    Returns (True, None) or (False, plain_error)."""
    parsed = None
    if percent is not None and str(percent).strip() != "":
        parsed = _decimal_or_none(percent)
        if (
            parsed is None
            or parsed <= 0
            or parsed > MAX_ACK_MATERIALITY_PERCENT
        ):
            return False, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}, "
                "or blank to clear it."
            )
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        if ack["rule"] not in NUMERIC_AGGREGATE_RULES:
            return False, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
        previous = ack["materiality_percent"]
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET materiality_percent = ? WHERE id = ?",
            (
                _decimal_text(parsed)
                if parsed is not None else None,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_materiality_set",
            "Warning acknowledgement materiality set",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_materiality_percent=previous,
            materiality_percent=(
                _decimal_text(parsed)
                if parsed is not None else None
            ),
        )
        return True, None
