"""Dataset archive and unarchive (track KX).

Extracted verbatim from ack_review.py: archiving keeps all
data and stops scheduling, freshness and acknowledgement
lifecycle alerts; unarchiving shifts frozen review and
provisional windows by the archived duration. ack_review
re-exports set_dataset_archived so existing callers are
unchanged; patch it in this module, the canonical home.
Leaf module: imports ack_core, audit, timeutil, and the
standard library only; never imports ack_review,
ack_lifecycle, acks, or store.
"""

from datetime import datetime

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_owned_dataset = _ack_core_module._owned_dataset


def set_dataset_archived(
    db_path, dataset_id, user_id, archived, now=None
):
    """Archive or unarchive a dataset. Archiving keeps all
    data and stops scheduling, freshness and acknowledgement
    lifecycle alerts. Review deadlines and provisional
    windows freeze: unarchiving shifts them by the archived
    duration, so remaining time is preserved and archive
    cycles cannot mint fresh windows or snoozes. Owner only,
    audited. Returns (True, None) or (False, plain_error)."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        if archived and row["archived_at"]:
            return False, "That dataset is already archived."
        if not archived and not row["archived_at"]:
            return False, "That dataset is not archived."
        conn.execute(
            "UPDATE datasets SET archived_at = ? WHERE id = ?",
            (now_iso if archived else None, dataset_id),
        )
        if not archived and row["archived_at"]:
            frozen = (
                datetime.fromisoformat(now_iso)
                - datetime.fromisoformat(row["archived_at"])
            )
            if frozen.total_seconds() > 0:
                for column in (
                    "review_deadline_at",
                    "backfill_provisional_until",
                ):
                    rows = conn.execute(
                        f"SELECT id, {column} AS stamp"
                        " FROM warning_acknowledgements"
                        f" WHERE dataset_id = ?"
                        f" AND {column} IS NOT NULL",
                        (dataset_id,),
                    ).fetchall()
                    for ack_row in rows:
                        shifted = (
                            datetime.fromisoformat(
                                ack_row["stamp"]
                            )
                            + frozen
                        ).isoformat()
                        conn.execute(
                            "UPDATE warning_acknowledgements"
                            f" SET {column} = ? WHERE id = ?",
                            (shifted, ack_row["id"]),
                        )
        _audit(
            conn,
            "dataset_archived" if archived
            else "dataset_unarchived",
            "Dataset archived" if archived
            else "Dataset unarchived",
            user_id,
            row["workspace_id"],
            dataset_id,
        )
        return True, None
