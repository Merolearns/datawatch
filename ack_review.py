"""Warning acknowledgement review, archive, and queues (track GP).

Extracted verbatim from ack_lifecycle.py: the snapshot history
writer, review deadlines and snoozes, and dataset archive.
The review/near-ceiling/expiry queues moved to
ack_queues.py (track IR), dataset archive moved to
ack_archive.py (track KX), and the snapshot history writer
and review deadline set, mark, and clear moved to
ack_review_deadline.py (track OB); all are re-exported here. ack_lifecycle re-exports every
name here so existing callers are unchanged; patch them in this
module, the canonical home. Leaf module: imports ack_core,
ack_matcher, audit, timeutil, and the standard library only.
"""

import json
from datetime import datetime, timedelta

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
ACK_SNAPSHOT_HISTORY_KEEP = (
    _ack_core_module.ACK_SNAPSHOT_HISTORY_KEEP
)
_connect = _ack_core_module._connect
_owned_dataset = _ack_core_module._owned_dataset
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_utc_now = _ack_core_module._utc_now
ack_cadence_windows = _ack_core_module.ack_cadence_windows
ack_is_legacy = _ack_core_module.ack_is_legacy
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active

# Queues live in ack_queues.py; re-exported here so every
# existing caller is unchanged. Patch them in ack_queues.
import ack_queues as _ack_queues_module
ack_review_queue = _ack_queues_module.ack_review_queue
near_ceiling_acknowledgements = (
    _ack_queues_module.near_ceiling_acknowledgements
)
upcoming_ack_expiries = _ack_queues_module.upcoming_ack_expiries
latest_warning_groups = _ack_queues_module.latest_warning_groups

# Dataset archive lives in ack_archive.py; re-exported here
# so every existing caller is unchanged. Patch it in
# ack_archive.
import ack_archive as _ack_archive_module
set_dataset_archived = _ack_archive_module.set_dataset_archived

# Review deadline lifecycle lives in
# ack_review_deadline.py; re-exported here so every
# existing caller is unchanged. Patch it in
# ack_review_deadline. Note the seam: the snooze below
# resolves the history writer through this module's
# binding, so stubbing the writer for the snooze means
# patching ack_review, while stubbing it for the set,
# mark, and clear functions means patching
# ack_review_deadline.
import ack_review_deadline as _ack_review_deadline_module
_record_snapshot_history = (
    _ack_review_deadline_module._record_snapshot_history
)
set_ack_review_deadline = (
    _ack_review_deadline_module.set_ack_review_deadline
)
mark_ack_review_alerted = (
    _ack_review_deadline_module.mark_ack_review_alerted
)
clear_ack_review_deadline = (
    _ack_review_deadline_module.clear_ack_review_deadline
)


def snooze_ack_review_deadline(
    db_path, ack_id, dataset_id, user_id, reason, now=None
):
    """Snooze one forced-review deadline once, for one cadence
    window, with the owner's reason recorded on the
    acknowledgement (never in alerts or audit metadata).
    Extends from the later of now and the current deadline, so
    snoozing a paused acknowledgement resumes it. Returns
    (True, new_deadline_iso) or (False, plain_error)."""
    reason = (reason or "").strip()
    if not reason:
        return False, (
            "Enter a short reason for snoozing this review "
            "deadline."
        )
    if len(reason) > 200:
        return False, (
            "Keep the snooze reason to 200 characters or fewer."
        )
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
            return False, (
                "That acknowledgement is no longer active."
            )
        if not ack["review_deadline_at"] or not ack_is_legacy(
            dict(ack)
        ):
            return False, (
                "That acknowledgement has no review deadline "
                "to snooze."
            )
        if ack["review_snoozed_at"]:
            return False, (
                "This review deadline was already snoozed "
                "once. Set explicit limits, deliver a real "
                "file, or archive the dataset instead."
            )
        windows = ack_cadence_windows(db_path, dataset_id)
        window_days = windows["review_days"]
        review_basis = json.dumps(
            cadence_basis_snapshot(
                windows, "review", now=now_dt
            )
        )
        base = max(now_iso, ack["review_deadline_at"])
        new_deadline = (
            datetime.fromisoformat(base)
            + timedelta(days=window_days)
        ).isoformat()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = ?,"
            " review_basis = ?,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL,"
            " review_snoozed_at = ?,"
            " review_snooze_reason = ?"
            " WHERE id = ? AND review_snoozed_at IS NULL"
            " AND review_deadline_at IS NOT NULL",
            (
                new_deadline, review_basis, now_iso, reason,
                ack_id,
            ),
        )
        if cur.rowcount == 0:
            return False, (
                "This review deadline was already snoozed "
                "once."
            )
        _record_snapshot_history(
            conn, ack_id, "review", "review_snoozed",
            review_basis, new_deadline, now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_review_snoozed",
            "Legacy warning acknowledgement review deadline "
            "snoozed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            snooze_window_days=window_days,
        )
        return True, new_deadline
