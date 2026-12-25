"""Group rename review: locate the current suggestion (track SH).

Extracted verbatim from group_rename_review; group_rename_review
re-exports find_rename_suggestion so existing callers are
unchanged. Patch target for find_rename_suggestion is
group_rename_lookup. Imports acks, engine,
group_rename_suggestions, and the standard library only; never
imports group_rename_review, group_rename, or store.
"""

import json

import acks as _acks_module
import engine
from group_rename_suggestions import _contract_headers, _latest_run_source

_owned_dataset = _acks_module._owned_dataset


def find_rename_suggestion(
    conn, dataset_id, user_id, *, expected, arrived, list_name,
    rule_index, run_id=None, contract_version_id=None,
):
    """Verify the guards and locate the current rename suggestion.

    Runs inside the caller's open transaction. Checks ownership,
    that the contract has not changed since the suggestion page
    was rendered, and that no newer run has arrived; then reloads
    the contract, recomputes the suggestions from the latest run,
    and finds the one matching expected, arrived, and the named
    list (or the rule's embedded list). Returns (row, contract,
    match, None) on success or (None, None, None, error) with the
    exact refusal wording the accept route has always returned.
    """
    row = _owned_dataset(conn, dataset_id, user_id)
    if row is None:
        return None, None, None, "Dataset not found."
    if (
        contract_version_id is not None
        and row["current_contract_version_id"]
        != contract_version_id
    ):
        return None, None, None, (
            "The contract changed since this suggestion. "
            "Review the current suggestions."
        )
    latest_id, text, _created = _latest_run_source(conn, dataset_id)
    if text is None or (run_id is not None and run_id != latest_id):
        return None, None, None, (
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
        return None, None, None, (
            "That rename is no longer suggested by the latest "
            "run. Review the current suggestions."
        )
    return row, contract, match, None
