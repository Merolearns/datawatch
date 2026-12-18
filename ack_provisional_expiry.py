"""Provisional backfill expiry (track KE ack lifecycle split).

Extracted verbatim from ack_lifecycle.py: provisional guards
expiring soon (reminder alert) and auto-confirm of expired
provisional guards. ack_lifecycle re-exports both names so
existing callers are unchanged; patch them in this module,
the canonical home. Leaf module: imports ack_core,
ack_review, audit, timeutil, and the standard library only;
never imports ack_lifecycle, acks, or store.
"""

from datetime import timedelta

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_is_sample_contract_json = _ack_core_module._is_sample_contract_json

import ack_review as _ack_review_module
_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)


def provisional_backfills_expiring(db_path, now=None, days=3):
    """Provisional recorded guards whose auto-confirm date
    falls within the next days, for the reminder alert."""
    now = now or timeutil.utc_now()
    until = (now + timedelta(days=days)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until > ?"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now.isoformat(), until),
        ).fetchall()
    return [dict(row) for row in rows]


def confirm_expired_provisional_backfills(db_path, now=None):
    """Auto-confirm provisional guards whose review window has
    passed. Returns one dict per acknowledgement confirmed,
    for the owner alert; audited here, metadata only. Sample
    datasets are excluded like other acknowledgement alerts.
    """
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    confirmed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT a.*, d.user_id, d.workspace_id,"
            " d.name AS dataset_name, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now_iso,),
        ).fetchall()
        for ack in rows:
            if _is_sample_contract_json(ack["contract_json"]):
                continue
            cur = conn.execute(
                "UPDATE warning_acknowledgements SET"
                " backfill_provisional_until = NULL,"
                " backfill_confirmed_at = ?"
                " WHERE id = ?"
                " AND backfill_provisional_until IS NOT NULL"
                " AND backfill_provisional_until <= ?",
                (now_iso, ack["id"], now_iso),
            )
            if cur.rowcount == 0:
                continue
            _record_snapshot_history(
                conn, ack["id"], "provisional",
                "provisional_auto_confirmed",
                ack["provisional_basis"],
                ack["backfill_provisional_until"], now_iso,
            )
            _audit(
                conn,
                "warning_acknowledgement_backfill_auto_confirmed",
                "Provisional acknowledgement limits "
                "auto-confirmed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                ceiling=ack["ceiling"],
                deviation_bounded=(
                    ack["deviation_bound"] is not None
                ),
            )
            confirmed.append({
                "id": ack["id"],
                "dataset_id": ack["dataset_id"],
                "dataset_name": ack["dataset_name"],
                "column_name": ack["column_name"],
                "rule": ack["rule"],
                "ceiling": ack["ceiling"],
                "deviation_bound": ack["deviation_bound"],
            })
    return confirmed
