"""Expected groups, named lists, and rename entry (track HZ).

Extracted verbatim from cross_validation.py: expected group
and named list validation, plus the rename suggestion entry
point. cross_validation re-exports every name here so
existing callers are unchanged. This leaf never imports
cross_validation, cross_rules or engine; patch names here,
not on cross_validation, to affect internal calls.

The validation trio (group_values_problem,
_validate_expected_lists, _validate_expected_groups) moved to
expected_group_validation in track QY and is re-exported here
by identity; patch those names on expected_group_validation,
not here, to affect their internal calls.
"""

from primitives import type_is_valid
from cross_core import (
    GROUP_KINDS,
    expected_group_values,
)
from cross_aggregate import _filtered_rows, pair_group_renames
from expected_group_validation import (  # noqa: F401
    _validate_expected_groups,
    _validate_expected_lists,
    group_values_problem,
)


def expected_group_renames(contract, rows, headers):
    """Likely group renames in one delivery, for owner review.

    For each grouped rule with expected groups (embedded or named
    list), pairs a missing expected group with a look-alike arrived
    group (see pair_group_renames). Presence counts the same rows
    evaluation counts: the rule filter applies, and blank or
    type-invalid group cells do not count as arrived. headers maps
    contract column names to the file header that arrived (alias
    resolved), or None when the column did not arrive. Returns
    [{list_name, rule_index, group_by, expected, arrived}], deduped
    so rules sharing one named list suggest the rename once.
    Nothing is applied here; accepting is the owner's action.
    """
    columns = {
        column["name"]: column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    suggestions = []
    seen = set()
    for index, rule in enumerate(
        (contract or {}).get("cross_rules") or []
    ):
        if not isinstance(rule, dict):
            continue
        if rule.get("kind") not in GROUP_KINDS:
            continue
        expected = expected_group_values(contract, rule)
        if not expected:
            continue
        group_by = rule.get("group_by")
        group_column = columns.get(group_by)
        if group_column is None:
            continue
        header = headers.get(group_by)
        if header is None:
            present = set()
        else:
            if rule.get("filter_column") is not None and (
                headers.get(rule["filter_column"]) is None
            ):
                # Evaluation skips the rule whole when a referenced
                # column did not arrive; no presence, no pairing.
                continue
            matched, _filtered, _skipped = _filtered_rows(
                rule, rows, columns, headers
            )
            present = set()
            for _index, row in matched:
                group = row.get(header, "")
                if group and type_is_valid(
                    group,
                    group_column.get("type", "string"),
                    group_column.get("date_format"),
                ):
                    present.add(group)
        missing = [g for g in expected if g not in present]
        unexpected = [g for g in present if g not in set(expected)]
        for old, new in pair_group_renames(missing, unexpected).items():
            list_name = rule.get("expected_list")
            key = (list_name or index, old, new)
            if key in seen:
                continue
            seen.add(key)
            suggestions.append(
                {
                    "list_name": list_name,
                    "rule_index": index,
                    "group_by": group_by,
                    "expected": old,
                    "arrived": new,
                }
            )
    return suggestions
