"""Group rename review: accept and dismiss (track IP).

Extracted verbatim from group_rename.py; group_rename re-exports
every name here so existing callers are unchanged. Patch target
for these functions and constants is group_rename_review.
Imports acks, audit, dbconn, engine, timeutil,
group_rename_suggestions, and the standard library only; never
imports group_rename or store.
"""

import json
from datetime import timedelta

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


MAX_RENAME_TRANSITION_DELIVERIES = 100
MAX_RENAME_TRANSITION_DAYS = 365


def accept_group_rename(
    db_path, dataset_id, user_id, *, list_name, rule_index,
    expected, arrived, run_id=None, contract_version_id=None,
    transition_deliveries=None, transition_days=None,
):
    """Accept a suggested group rename as a new contract version.

    Replaces the expected value with the arrived one in the named
    list (or the rule's embedded list), so every rule reading that
    list follows. With transition_deliveries or transition_days,
    both names stay in the list for that span instead: either name
    satisfies presence while the transition runs, then the old
    name drops automatically (see record_group_rename_delivery
    and expire_group_rename_transitions). Guards: owner only, the
    rename must still be a current suggestion on the latest run
    (no arbitrary edits through this route, no stale page), the
    new value must fit the contract (allowed lists, filters, caps
    revalidated whole). Audit metadata carries counts and version
    numbers only, never the values. Returns (new_version_no,
    None) or (None, error).
    """
    if transition_deliveries is not None and transition_days is not None:
        return None, (
            "Pick one transition span: a number of deliveries or "
            "a number of days, not both."
        )
    if transition_deliveries is not None and not (
        isinstance(transition_deliveries, int)
        and not isinstance(transition_deliveries, bool)
        and 1 <= transition_deliveries
        <= MAX_RENAME_TRANSITION_DELIVERIES
    ):
        return None, (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DELIVERIES} deliveries."
        )
    if transition_days is not None and not (
        isinstance(transition_days, int)
        and not isinstance(transition_days, bool)
        and 1 <= transition_days <= MAX_RENAME_TRANSITION_DAYS
    ):
        return None, (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DAYS} days."
        )
    transition = (
        transition_deliveries is not None or transition_days is not None
    )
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
                "Review the latest run before accepting renames."
            )
        contract = json.loads(row["contract_json"])
        try:
            rows = engine.parse_csv_text(text)
        except ValueError:
            rows = []
        headers = _contract_headers(contract, rows)
        current = engine.expected_group_renames(contract, rows, headers)
        match = next(
            (
                suggestion
                for suggestion in current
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
        if list_name:
            values = (contract.get("expected_lists") or {}).get(
                list_name
            )
            if not isinstance(values, list) or expected not in values:
                return None, "That expected list has changed."
            if arrived in values:
                return None, "That group is already in the list."
            contract["expected_lists"][list_name] = (
                [*values, arrived]
                if transition
                else [
                    arrived if value == expected else value
                    for value in values
                ]
            )
            list_count = len(contract["expected_lists"][list_name])
        else:
            rules = contract.get("cross_rules") or []
            if not 0 <= rule_index < len(rules):
                return None, "That rule has changed."
            values = rules[rule_index].get("expected_groups") or []
            if expected not in values:
                return None, "That expected list has changed."
            if arrived in values:
                return None, "That group is already in the list."
            rules[rule_index]["expected_groups"] = (
                [*values, arrived]
                if transition
                else [
                    arrived if value == expected else value
                    for value in values
                ]
            )
            list_count = len(rules[rule_index]["expected_groups"])
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError as exc:
            return None, str(exc)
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
        if transition:
            expires_at = (
                (
                    timeutil.utc_now()
                    + timedelta(days=transition_days)
                ).isoformat()
                if transition_days is not None
                else None
            )
            conn.execute(
                "INSERT INTO group_rename_transitions"
                " (dataset_id, list_name, rule_index, group_by,"
                " old_value, new_value, remaining_deliveries,"
                " expires_at, contract_version_id,"
                " created_by_user_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_id,
                    list_name or "",
                    -1 if list_name else rule_index,
                    match["group_by"],
                    expected,
                    arrived,
                    transition_deliveries,
                    expires_at,
                    version_id,
                    user_id,
                    _utc_now(),
                ),
            )
        _audit(
            conn,
            (
                "expected_group_rename_transition_started"
                if transition
                else "expected_group_renamed"
            ),
            (
                "Expected group rename transition started; "
                f"contract version {new_no} created"
                if transition
                else "Expected group rename accepted; contract "
                f"version {new_no} created"
            ),
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            list_count=list_count,
            named_list=bool(list_name),
            transition_deliveries=transition_deliveries,
            transition_days=transition_days,
        )
        return new_no, None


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
