"""Group rename suggestions for owner review (track HQ).

Extracted verbatim from group_rename.py; group_rename re-exports
every name here so existing callers are unchanged, and imports
the shared latest-run and header helpers back for its resident
populate, accept, and dismiss code. Imports dbconn, engine, and
the standard library only; never imports group_rename or store.
Patch target for these functions is group_rename_suggestions.
"""

import json

import dbconn
import engine

_connect = dbconn.connect

def _latest_run_source(conn, dataset_id):
    """(run_id, source_text, created_at) of the latest run.

    (None, None, None) when there is no run or it kept no source.
    """
    row = conn.execute(
        "SELECT id, source_csv_text, created_at FROM runs"
        " WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()
    if row is None or row["source_csv_text"] is None:
        return None, None, None
    return row["id"], row["source_csv_text"], row["created_at"]


def _contract_headers(contract, rows):
    """Contract column name to arrived file header (alias resolved)."""
    arrived = set(rows[0]) if rows else set()
    headers = {}
    for column in (contract or {}).get("columns", []):
        if not isinstance(column, dict) or not column.get("name"):
            continue
        name = column["name"]
        if name in arrived:
            headers[name] = name
            continue
        headers[name] = next(
            (
                alias
                for alias in column.get("aliases") or []
                if alias in arrived
            ),
            None,
        )
    return headers


def group_rename_suggestions(
    db_path, dataset_id, contract, contract_version_id=None
):
    """Likely group renames on the latest run, for owner review.

    Returns [{list_name, rule_index, group_by, expected, arrived,
    run_id, run_created_at, rule_count, contract_version_id}].
    Only suggestions already proven acceptable (the renamed
    contract validates whole) are offered, so the button never
    dead-ends. Dismissed pairs stay hidden until the contract or
    list changes (a new contract version). Empty when the latest
    run kept no source text.
    """
    with _connect(db_path) as conn:
        run_id, text, created_at = _latest_run_source(conn, dataset_id)
        if contract_version_id is None:
            row = conn.execute(
                "SELECT current_contract_version_id FROM datasets"
                " WHERE id = ?",
                (dataset_id,),
            ).fetchone()
            contract_version_id = (
                row["current_contract_version_id"] if row else None
            )
        dismissed = {
            (
                row["list_name"],
                row["rule_index"],
                row["expected"],
                row["arrived"],
            )
            for row in conn.execute(
                "SELECT list_name, rule_index, expected, arrived"
                " FROM group_rename_dismissals"
                " WHERE dataset_id = ?"
                " AND contract_version_id IS ?",
                (dataset_id, contract_version_id),
            ).fetchall()
        }
    if text is None:
        return []
    try:
        rows = engine.parse_csv_text(text)
    except ValueError:
        return []
    headers = _contract_headers(contract, rows)
    rules = (contract or {}).get("cross_rules") or []
    suggestions = []
    for suggestion in engine.expected_group_renames(
        contract, rows, headers
    ):
        if (
            suggestion["list_name"] or "",
            -1 if suggestion["list_name"] else suggestion["rule_index"],
            suggestion["expected"],
            suggestion["arrived"],
        ) in dismissed:
            continue
        if suggestion["list_name"]:
            rule_count = sum(
                1
                for rule in rules
                if isinstance(rule, dict)
                and rule.get("expected_list")
                == suggestion["list_name"]
            )
        else:
            rule_count = 1
        # Prove acceptance would succeed before offering it: the
        # arrived value must fit every rule reading the list.
        mutated = json.loads(json.dumps(contract))
        if suggestion["list_name"]:
            values = mutated["expected_lists"][
                suggestion["list_name"]
            ]
            mutated["expected_lists"][suggestion["list_name"]] = [
                suggestion["arrived"]
                if value == suggestion["expected"]
                else value
                for value in values
            ]
        else:
            rule = mutated["cross_rules"][suggestion["rule_index"]]
            rule["expected_groups"] = [
                suggestion["arrived"]
                if value == suggestion["expected"]
                else value
                for value in rule.get("expected_groups") or []
            ]
        try:
            engine.validate_contract(mutated)
        except ValueError:
            continue
        suggestions.append(
            {
                **suggestion,
                "run_id": run_id,
                "run_created_at": created_at,
                "rule_count": rule_count,
                "contract_version_id": contract_version_id,
            }
        )
    return suggestions
