"""Group-unique rule evaluation (track NZ).

Extracted verbatim from cross_aggregate.py: the group_unique
branch of the aggregate rule dispatcher, which judges that a
column's values do not repeat within any one group. The grouped
aggregate rules and shared helpers live in cross_group.py;
cross_aggregate re-exports the name here so existing callers
are unchanged. This leaf never imports cross_aggregate,
cross_rules, or engine; patch the name here, not on
cross_aggregate, for internal calls.
"""

from cross_group import (  # noqa: F401
    _expected_group_failures,
    _filtered_rows,
    _report_group_failures,
    _zero_filter_failure,
)
from primitives import _violation, type_is_valid


def _evaluate_group_unique(
    rule, rows, columns, headers, arrived, violations,
    severity="error",
):
    """One group_unique rule.

    Returns (checks, skipped, filtered): checks judged, operand
    cells excluded as blank or invalid, and rows excluded by the
    rule's filter. A group counts as present when a row carries
    a valid group value, even if that row's judged cell cannot
    be judged.
    """
    kind = "group_unique"
    column, group_by = rule["column"], rule["group_by"]
    matched, filtered, filter_skipped = _filtered_rows(
        rule, rows, columns, headers
    )
    if rule.get("filter_column") is not None and not matched:
        failures, checks = _expected_group_failures(
            rule, set(), filtered, 0
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, filter_skipped, filtered
        _zero_filter_failure(
            rule, kind, column, violations, severity
        )
        return 1, filter_skipped, filtered
    seen = {}
    present = set()
    checks = 0
    ungroupable = 0
    for row_idx, row in matched:
        value = row.get(arrived[0], "")
        group = row.get(arrived[1], "")
        if group == "" or not type_is_valid(
            group, columns[group_by].get("type", "string"),
            columns[group_by].get("date_format"),
        ):
            ungroupable += 1
            continue
        # The group arrived even when this row's value cell
        # cannot be judged; presence is about the group.
        present.add(group)
        if value == "" or not type_is_valid(
            value, columns[column].get("type", "string"),
            columns[column].get("date_format"),
        ):
            continue
        checks += 1
        key = (group, value)
        if key in seen:
            violations.append(
                _violation(
                    row_idx + 1,
                    column,
                    "group_unique",
                    f"{column} {value!r} repeats within "
                    f"{group_by} {group!r}; first appeared in "
                    f"row {seen[key]}",
                    value,
                    severity,
                    group=group,
                    group_by=group_by,
                )
            )
        else:
            seen[key] = row_idx + 1
    presence, presence_checks = _expected_group_failures(
        rule, present, filtered, len(matched), ungroupable
    )
    _report_group_failures(
        presence, violations, kind, severity, group_by
    )
    return checks + presence_checks, filter_skipped, filtered
