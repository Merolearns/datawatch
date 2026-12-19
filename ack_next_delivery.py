"""Next-delivery acknowledgement claiming (track LY split).

Extracted verbatim from ack_ceiling.py: atomically claiming
next-delivery acknowledgements for the delivery being validated
and attaching the claiming run id once the run is saved.
ack_ceiling re-exports both names so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_core, audit, and the standard library only.
"""

import audit as _audit_module

_audit = _audit_module._audit

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_utc_now = _ack_core_module._utc_now


def claim_next_delivery_acknowledgements(db_path, ack_ids):
    """Atomically claim next-delivery acknowledgements for the
    delivery being validated. Returns the ids this delivery won;
    a concurrent delivery that loses the claim does not get the
    benefit. The run id is attached after the run is saved."""
    claimed = []
    if not ack_ids:
        return claimed
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            cur = conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_at = ?"
                " WHERE id = ? AND consumed_at IS NULL"
                " AND revoked_at IS NULL"
                " AND scope = 'next_delivery'",
                (_utc_now(), ack_id),
            )
            if cur.rowcount:
                claimed.append(ack_id)
    return claimed


def consume_next_delivery_acknowledgements(db_path, ack_ids, run_id):
    """Attach the claiming delivery's run id to claimed
    next-delivery acknowledgements and audit the consumption
    (metadata only: acknowledgement and run ids)."""
    if not ack_ids:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            ack = conn.execute(
                "SELECT a.dataset_id, d.user_id, d.workspace_id"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ? AND a.consumed_run_id IS NULL"
                " AND a.scope = 'next_delivery'",
                (ack_id,),
            ).fetchone()
            if ack is None:
                continue
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_run_id = ? WHERE id = ?",
                (run_id, ack_id),
            )
            _audit(
                conn,
                "warning_acknowledgement_consumed",
                "Next-delivery warning acknowledgement consumed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack_id,
                run_id=run_id,
            )
