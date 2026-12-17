"""Warning acknowledgement listing and revocation (track HT).

Extracted verbatim from ack_create.py: listing a dataset's
warning acknowledgements with plain status, matched trend,
and snapshot history, and revoking one. ack_create
re-exports both names so existing callers are unchanged;
patch them in this module, the canonical home. Leaf module:
imports ack_core, ack_matcher, audit, timeutil, and the
standard library only.
"""

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
ACK_MATCHED_TREND_SHOW = _ack_core_module.ACK_MATCHED_TREND_SHOW
ACK_SNAPSHOT_HISTORY_SHOW = (
    _ack_core_module.ACK_SNAPSHOT_HISTORY_SHOW
)
_connect = _ack_core_module._connect
_owned_dataset = _ack_core_module._owned_dataset
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_utc_now = _ack_core_module._utc_now
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_review_paused = _ack_core_module.ack_review_paused

import ack_matcher as _ack_matcher_module
_ack_status = _ack_matcher_module._ack_status


def list_warning_acknowledgements(db_path, dataset_id, user_id, now=None):
    """Newest first, each with a plain status word, or None when the
    user does not own the dataset."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? ORDER BY id DESC LIMIT 100",
            (dataset_id,),
        ).fetchall()
    trend = {}
    if rows:
        with _connect(db_path) as conn:
            history = conn.execute(
                "SELECT acknowledgement_id, matched_count"
                " FROM ack_matched_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history:
            bucket = trend.setdefault(item["acknowledgement_id"], [])
            if len(bucket) < ACK_MATCHED_TREND_SHOW:
                bucket.append(item["matched_count"])
    snapshot_history = {}
    snapshot_history_total = {}
    if rows:
        with _connect(db_path) as conn:
            history_rows = conn.execute(
                "SELECT acknowledgement_id, kind, event,"
                " basis_json, window_days, operative_date,"
                " created_at FROM ack_snapshot_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history_rows:
            snapshot_history_total[item["acknowledgement_id"]] = (
                snapshot_history_total.get(
                    item["acknowledgement_id"], 0
                ) + 1
            )
            bucket = snapshot_history.setdefault(
                item["acknowledgement_id"], []
            )
            if len(bucket) < ACK_SNAPSHOT_HISTORY_SHOW:
                bucket.append({
                    "kind": item["kind"],
                    "event": item["event"],
                    "basis": _parse_cadence_basis(
                        item["basis_json"]
                    ),
                    "window_days": item["window_days"],
                    "operative_date": item["operative_date"],
                    "created_at": item["created_at"],
                })
    result = []
    for ack in rows:
        entry = dict(ack)
        entry["status"] = _ack_status(
            ack, row["current_contract_version_id"], now_iso
        )
        entry["active"] = entry["status"] == "active"
        entry["near_ceiling"] = bool(
            entry["active"] and ack_near_ceiling(entry)
        )
        entry["provisional"] = bool(
            entry["active"]
            and entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        entry["review_paused"] = bool(
            entry["active"]
            and ack_review_paused(entry, now_iso)
        )
        entry["legacy"] = ack_is_legacy(entry)
        entry["provisional_basis"] = _parse_cadence_basis(
            entry.get("provisional_basis")
        )
        entry["review_basis"] = _parse_cadence_basis(
            entry.get("review_basis")
        )
        # Last deliveries matched volume, oldest first, as plain
        # numbers. Acknowledgements from before the history fall
        # back to their latest matched count alone.
        matched_trend = list(reversed(trend.get(entry["id"], [])))
        if not matched_trend and entry.get("last_matched_count") is not None:
            matched_trend = [entry["last_matched_count"]]
        entry["matched_trend"] = matched_trend
        entry["snapshot_history"] = snapshot_history.get(
            entry["id"], []
        )
        entry["snapshot_history_total"] = (
            snapshot_history_total.get(entry["id"], 0)
        )
        result.append(entry)
    return result


def revoke_warning_acknowledgement(db_path, ack_id, dataset_id, user_id):
    """Owner only. Returns True when an active acknowledgement was
    revoked; the warning counts again from the next run."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET revoked_at = ?"
            " WHERE id = ? AND dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL",
            (_utc_now(), ack_id, dataset_id),
        )
        if cur.rowcount == 0:
            return False
        _audit(
            conn,
            "warning_acknowledgement_revoked",
            "Warning acknowledgement revoked",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
        )
        return True
