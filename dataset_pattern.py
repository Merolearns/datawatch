"""Dataset pattern blocking (track LK).

Extracted verbatim from dataset_crud.py: the ReDoS pattern
guard flag set and read. dataset_crud re-exports both names,
so datasets and store keep the same objects and callers are
unchanged. dataset_pattern is canonical for patching these
names.
"""

import audit as _audit_module
import dbconn

_audit = _audit_module._audit
_connect = dbconn.connect


def set_pattern_blocked(db_path, dataset_id, blocked, contract_version_id=None):
    """Flag a dataset whose pattern tripped the ReDoS guard.

    The scheduler never re-runs a blocked dataset. Clearing the flag with
    contract_version_id given only succeeds while that version is still
    the dataset's current contract, so a run against a stale snapshot
    cannot unblock an edited dataset. Transitions are audit-logged.
    Returns True when the flag changed.
    """
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE datasets SET pattern_blocked = ?"
            " WHERE id = ? AND pattern_blocked != ?"
            " AND (? IS NULL OR current_contract_version_id = ?)",
            (
                1 if blocked else 0,
                dataset_id,
                1 if blocked else 0,
                contract_version_id,
                contract_version_id,
            ),
        )
        if cur.rowcount == 0:
            return False
        row = conn.execute(
            "SELECT workspace_id FROM datasets WHERE id = ?", (dataset_id,)
        ).fetchone()
        event = "dataset_blocked" if blocked else "dataset_unblocked"
        summary = (
            "Dataset blocked by the pattern guard"
            if blocked
            else "Dataset unblocked after a passing check"
        )
        _audit(conn, event, summary, None, row["workspace_id"], dataset_id)
        return True


def is_pattern_blocked(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT pattern_blocked FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        return bool(row and row["pattern_blocked"])
