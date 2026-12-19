"""Group rename dismissals (track LM).

Extracted verbatim from group_rename_review; group_rename_review
re-exports dismiss_group_rename so existing callers are
unchanged. Patch target for this function is
group_rename_dismiss. Imports acks, audit, dbconn, engine,
timeutil, group_rename_suggestions, and the standard library
only; never imports group_rename, group_rename_review, or
store.
"""

import json

import acks as _acks_module
import audit as _audit_module
import dbconn
import engine
import timeutil
from group_rename_suggestions import _contract_headers, _latest_run_source

_audit = _audit_module._audit
_owned_dataset = _acks_module._owned_dataset
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


def dismiss_group_rename(
    db_path, dataset_id, user_id, *, list_name, rule_index,
    expected, arrived, run_id=None, contract_version_id=None,
):
    """Dismiss a suggested group rename for this contract version.

    The pair stays hidden until the contract or list changes (a
    new contract version), then the suggestion can return. Same
    guards as accepting: owner only, still a current suggestion
    on the latest run, no stale page. Audited with counts and
    booleans only, never the values. Returns (True, None) or
    (None, error); dismissing twice is a quiet success.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        if (
            contract_version_id is not None
            and row["current_contract_version_id"]
            != contract_version_id
        ):
            return None, (
                "The contract changed since this suggestion. "
                "Review the current suggestions."
            )
        latest_id, text, _created = _latest_run_source(conn, dataset_id)
        if text is None or (run_id is not None and run_id != latest_id):
            return None, (
                "A newer run has arrived since this suggestion. "
                "Review the latest run before dismissing renames."
            )
        contract = json.loads(row["contract_json"])
        try:
            rows = engine.parse_csv_text(text)
        except ValueError:
            rows = []
        headers = _contract_headers(contract, rows)
        match = next(
            (
                suggestion
                for suggestion in engine.expected_group_renames(
                    contract, rows, headers
                )
                if suggestion["expected"] == expected
                and suggestion["arrived"] == arrived
                and (
                    suggestion["list_name"] == list_name
                    if list_name
                    else suggestion["list_name"] is None
                    and suggestion["rule_index"] == rule_index
                )
            ),
            None,
        )
        if match is None:
            return None, (
                "That rename is no longer suggested by the latest "
                "run. Review the current suggestions."
            )
        cur = conn.execute(
            "INSERT OR IGNORE INTO group_rename_dismissals"
            " (dataset_id, contract_version_id, list_name,"
            " rule_index, group_by, expected, arrived,"
            " created_by_user_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                row["current_contract_version_id"],
                list_name or "",
                -1 if list_name else rule_index,
                match["group_by"],
                expected,
                arrived,
                user_id,
                _utc_now(),
            ),
        )
        if cur.rowcount:
            _audit(
                conn,
                "expected_group_rename_dismissed",
                "Expected group rename suggestion dismissed",
                user_id,
                row["workspace_id"],
                dataset_id,
                named_list=bool(list_name),
            )
        return True, None
