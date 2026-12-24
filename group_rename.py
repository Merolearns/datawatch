"""Expected group lists: populate and rename review (track EN).

Extracted verbatim from store.py; store re-exports every name here
so existing callers are unchanged. Imports dbconn, engine, timeutil,
group_rename_transitions, group_rename_suggestions,
group_rename_review, and group_rename_dry_run only.
"""

import dbconn
import engine
import timeutil

_connect = dbconn.connect


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso

# Track HA: transition lifecycle lives in group_rename_transitions;
# re-exported identically so callers are unchanged. Patch target
# for these functions is group_rename_transitions.
import group_rename_transitions as _transitions_module

list_group_rename_transitions = (
    _transitions_module.list_group_rename_transitions
)
active_group_aliases = _transitions_module.active_group_aliases
_complete_group_rename_transition = (
    _transitions_module._complete_group_rename_transition
)
record_group_rename_delivery = (
    _transitions_module.record_group_rename_delivery
)
expire_group_rename_transitions = (
    _transitions_module.expire_group_rename_transitions
)

# Track HQ: rename suggestions live in group_rename_suggestions;
# re-exported identically so callers are unchanged, and the
# shared helpers are imported back for resident code. Patch
# target for these functions is group_rename_suggestions.
import group_rename_suggestions as _suggestions_module

_latest_run_source = _suggestions_module._latest_run_source
_contract_headers = _suggestions_module._contract_headers
group_rename_suggestions = (
    _suggestions_module.group_rename_suggestions
)



# Track IP: rename review lives in group_rename_review;
# re-exported identically so callers are unchanged. Patch target
# for these functions is group_rename_review; the transition
# constants live in group_rename_transition_span (track QD).
import group_rename_review as _review_module

MAX_RENAME_TRANSITION_DELIVERIES = (
    _review_module.MAX_RENAME_TRANSITION_DELIVERIES
)
MAX_RENAME_TRANSITION_DAYS = _review_module.MAX_RENAME_TRANSITION_DAYS
accept_group_rename = _review_module.accept_group_rename
dismiss_group_rename = _review_module.dismiss_group_rename

# Track RG: builder dry run lives in group_rename_dry_run;
# re-exported identically so callers are unchanged. Patch target
# for these functions is group_rename_dry_run.
import group_rename_dry_run as _dry_run_module

_latest_run_row = _dry_run_module._latest_run_row
dry_run_latest = _dry_run_module.dry_run_latest

# --- Expected group lists: populate and rename review -------------------
#
# Named expected lists live in the contract JSON, so they version,
# clone, export, and reactivate acknowledgements with the contract.
# The helpers below read the latest run's retained source text:
# populate offers its distinct group values for the builder, and
# rename review pairs a missing expected group with a look-alike
# arrival for the owner to accept or ignore. Nothing auto-applies.
#
# Rename lifecycle state lives beside the contract, not in it: a
# dismissal is bound to the contract version it was made under, so
# any contract or list change (a new version) lets the suggestion
# return; an accept-both transition keeps the old and new names in
# the list for a chosen number of deliveries or days, either name
# satisfies presence while it runs, and the old name drops
# automatically at the end with an audit entry and an alert.



def _init_group_rename_lifecycle(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS group_rename_dismissals (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            contract_version_id INTEGER,
            list_name TEXT NOT NULL DEFAULT '',
            rule_index INTEGER NOT NULL DEFAULT -1,
            group_by TEXT NOT NULL,
            expected TEXT NOT NULL,
            arrived TEXT NOT NULL,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (dataset_id, contract_version_id, list_name,
                    rule_index, expected, arrived)
        );
        CREATE TABLE IF NOT EXISTS group_rename_transitions (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            list_name TEXT NOT NULL DEFAULT '',
            rule_index INTEGER NOT NULL DEFAULT -1,
            group_by TEXT NOT NULL,
            old_value TEXT NOT NULL,
            new_value TEXT NOT NULL,
            remaining_deliveries INTEGER,
            expires_at TEXT,
            contract_version_id INTEGER,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            completed_at TEXT,
            completion_reason TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_rename_dismissals_dataset
            ON group_rename_dismissals (dataset_id, contract_version_id);
        CREATE INDEX IF NOT EXISTS idx_rename_transitions_dataset
            ON group_rename_transitions (dataset_id, completed_at);
        """
    )


def latest_group_values(db_path, dataset_id, contract):
    """Distinct group values from the latest delivery, per group column.

    Returns {group_by: {"values": [...], "total": n, "run_id": id}}
    for each column a grouped rule groups by. Values are sorted,
    blank and type-invalid cells excluded, capped at the expected
    list cap with the true total disclosed so truncation never
    looks complete. Empty when the latest run kept no source text.
    The builder fills a list from this for owner review; nothing
    is saved until the owner submits the contract form.
    """
    group_columns = []
    for rule in (contract or {}).get("cross_rules") or []:
        if (
            isinstance(rule, dict)
            and rule.get("kind") in engine.GROUP_KINDS
            and rule.get("group_by")
            and rule["group_by"] not in group_columns
        ):
            group_columns.append(rule["group_by"])
    if not group_columns:
        return {}
    with _connect(db_path) as conn:
        run_id, text, created_at = _latest_run_source(conn, dataset_id)
    if text is None:
        return {}
    try:
        rows = engine.parse_csv_text(text)
    except ValueError:
        return {}
    headers = _contract_headers(contract, rows)
    columns = {
        column["name"]: column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    result = {}
    for group_by in group_columns:
        header = headers.get(group_by)
        column = columns.get(group_by)
        if header is None or column is None:
            continue
        values = {
            row.get(header, "")
            for row in rows
            if row.get(header, "")
            and engine.type_is_valid(
                row.get(header, ""),
                column.get("type", "string"),
                column.get("date_format"),
            )
        }
        ordered = sorted(values)
        result[group_by] = {
            "values": ordered[:engine.MAX_EXPECTED_GROUPS],
            "total": len(ordered),
            "run_id": run_id,
            "run_created_at": created_at,
        }
    return result
