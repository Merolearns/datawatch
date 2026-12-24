"""Thirty-day acknowledgement renewal (track PG split).

Extracted verbatim from ack_ceiling.py: extending an active
30-day acknowledgement by 30 more days and clearing its expiry
alert markers so the new expiry warns again. ack_ceiling
re-exports the name so existing callers are unchanged; patch
it in this module, the canonical home. Leaf module: imports
ack_core, ack_matcher, audit, timeutil, and the standard
library only.
"""

from datetime import timedelta

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_owned_dataset = _ack_core_module._owned_dataset

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active


def renew_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Extend an active 30-day acknowledgement by 30 more days
    from now, so an expiry alert is actionable before the warning
    floods back. Clears the expiry alert markers so the new
    expiry warns again. Owner only, audit-logged. Returns
    (True, None) or (False, plain_error)."""
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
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
        if ack["scope"] != "days_30":
            return False, (
                "Only 30-day acknowledgements can be renewed. "
                "Revoke and acknowledge again to change the scope."
            )
        expires_at = (now_dt + timedelta(days=30)).isoformat()
        conn.execute(
            "UPDATE warning_acknowledgements SET expires_at = ?,"
            " expiry_alerted_at = NULL, expired_alerted_at = NULL"
            " WHERE id = ?",
            (expires_at, ack_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_renewed",
            "Warning acknowledgement renewed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=ack["scope"],
        )
        return True, None
