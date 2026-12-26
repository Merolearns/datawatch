"""Group rename review: write the new contract version (track UF).

Extracted verbatim from group_rename_review; group_rename_review
re-exports write_contract_version so existing callers are
unchanged. Patch target for write_contract_version is
group_rename_version_write. Imports timeutil and the standard
library only; never imports group_rename_review, group_rename,
or store.
"""

import json

import timeutil

_utc_now = timeutil.utc_now_iso


def write_contract_version(
    conn, dataset_id, user_id, contract, *, transition
):
    """Write the accepted contract as the dataset's next version.

    Numbers the new version one past the current maximum version
    number for the dataset, stores the serialized contract as a
    new contract_versions row with the plain change summary for
    the accept (or for the transition start), and points the
    dataset row at the new version. Returns (prev_no, new_no,
    version_id).
    """
    prev_no = conn.execute(
        "SELECT MAX(version_no) FROM contract_versions"
        " WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()[0] or 0
    new_no = prev_no + 1
    contract_json = json.dumps(contract)
    version_id = conn.execute(
        "INSERT INTO contract_versions (dataset_id, version_no,"
        " contract_json, created_by_user_id, change_summary,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            dataset_id,
            new_no,
            contract_json,
            user_id,
            (
                "Expected group rename transition started"
                if transition
                else "Expected group rename accepted"
            ),
            _utc_now(),
        ),
    ).lastrowid
    conn.execute(
        "UPDATE datasets SET contract_json = ?,"
        " current_contract_version_id = ? WHERE id = ?",
        (contract_json, version_id, dataset_id),
    )
    return prev_no, new_no, version_id
