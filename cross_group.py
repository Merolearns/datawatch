"""Grouped cross-rule evaluation (track HJ).

Extracted verbatim from cross_aggregate.py: grouped aggregate
rules, expected-group presence, and group failure reporting.
The filter, column-total, grouping, and note helpers grouped
and whole-file aggregate rules share live in
cross_group_helpers.py (track JM) and are re-exported here.
Group failure reporting and expected-group presence live in
cross_group_failures.py (track KZ) and are re-exported here.
cross_aggregate re-exports every name here so existing callers
are unchanged. This leaf never imports cross_aggregate,
cross_rules, or engine; patch grouped and helper names here,
not on cross_aggregate or cross_group_helpers, for the
resident calls in this module.
"""

from decimal import Decimal

from cross_group_failures import (  # noqa: F401
    _expected_group_failures,
    _report_group_failures,
    _zero_filter_failure,
)
from cross_group_helpers import (  # noqa: F401
    _column_total,
    _excluded_note,
    _filter_note,
    _filtered_rows,
    _group_rows,
)
from primitives import (
    _decimal,
    _exact_decimal,
    _show_decimal,
    _violation,
    type_is_valid,
)


def _evaluate_group_rule(rule, rows, columns, headers, violations, severity):
    """Grouped aggregate: one check per group present in the file.

    group_sum_equals sums a numeric column within each group and
    compares it with a constant every group must reach, or with a
    subtotal column repeating each group's expected sum on its
    rows. A subtotal column that disagrees with itself inside a
    group, or is blank or invalid on every row of the group, fails
    that group visibly instead of skipping it. group_count_band
    judges how many rows each group carries. An optional filter
    counts only matching rows, with the same skipped/filtered
    accounting and zero-match visible failure as whole-file
    aggregates. An expected-group list adds one presence check
    per listed group: a listed group with zero counted rows is a
    violation naming it, and strict mode also flags arrived
    groups outside the list. The check count covers every group
    judged plus every presence check.
    """
    kind = rule["kind"]
    group_by = rule["group_by"]
    attributed = (
        group_by if kind == "group_count_band" else rule["column"]
    )
    matched, filtered, filter_skipped = _filtered_rows(
        rule, rows, columns, headers
    )
    rows = [row for _, row in matched]
    if rule.get("filter_column") is not None and not rows:
        failures, checks = _expected_group_failures(
            rule, set(), filtered, 0
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, filter_skipped, filtered
        _zero_filter_failure(rule, kind, attributed, violations, severity)
        return 1, filter_skipped, filtered
    groups, ungroupable = _group_rows(
        rows, headers[group_by], columns[group_by]
    )
    skipped = ungroupable + filter_skipped
    if not groups:
        # A control that judged nothing must not look like a pass.
        # With an expected list, every listed group is missing and
        # each is named; without one, one check, one failure.
        failures, checks = _expected_group_failures(
            rule, set(), filtered, len(rows), ungroupable
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, skipped, filtered
        violations.append(
            _violation(
                None,
                attributed,
                kind,
                f"No {group_by} groups could be judged, so this "
                "grouped check could not run; every group cell "
                "was blank or invalid, or the file has no rows",
                None,
                severity,
            )
        )
        return 1, skipped, filtered
    failures = []
    if kind == "group_count_band":
        low, high = rule.get("min_rows"), rule.get("max_rows")
        for group in sorted(groups):
            count = len(groups[group])
            if low is not None and count < low:
                failures.append((
                    f"{group_by} {group!r} has {count} "
                    f"{'row' if count == 1 else 'rows'}, below the "
                    f"expected minimum of {low} rows per group",
                    str(count),
                    group_by,
                    group,
                ))
            elif high is not None and count > high:
                failures.append((
                    f"{group_by} {group!r} has {count} rows, above "
                    f"the expected maximum of {high} rows per group",
                    str(count),
                    group_by,
                    group,
                ))
        presence, presence_checks = _expected_group_failures(
            rule, set(groups), filtered, len(rows), ungroupable
        )
        failures += presence
        _report_group_failures(
                failures, violations, kind, severity, group_by
            )
        return len(groups) + presence_checks, skipped, filtered

    column = rule["column"]
    expected_column = rule.get("expected_column")
    tolerance = Decimal(str(rule.get("tolerance") or 0))
    for group in sorted(groups):
        group_rows = groups[group]
        total, excluded = _column_total(
            group_rows,
            headers[column],
            columns[column].get("type", "string"),
        )
        skipped += excluded
        if expected_column is None:
            expected = Decimal(str(rule["expected"]))
            expected_words = f"expected {_show_decimal(expected)}"
        else:
            totals = set()
            for row in group_rows:
                value = row.get(headers[expected_column], "")
                if value == "" or not type_is_valid(
                    value,
                    columns[expected_column].get("type", "string"),
                ):
                    continue
                number = _decimal(value)
                if number is not None:
                    totals.add(number.normalize())
            if not totals:
                failures.append((
                    f"{expected_column} is blank or invalid on "
                    f"every {group_by} {group!r} row, so that "
                    f"group's {column} subtotal could not be checked",
                    None,
                    expected_column,
                    group,
                ))
                continue
            if len(totals) > 1:
                shown = ", ".join(
                    _show_decimal(value)
                    for value in sorted(totals)[:3]
                )
                failures.append((
                    f"{expected_column} must hold one subtotal for "
                    f"{group_by} {group!r}, but it has "
                    f"{len(totals)} different values ({shown})",
                    None,
                    expected_column,
                    group,
                ))
                continue
            expected = totals.pop()
            expected_words = (
                f"expected the {expected_column} subtotal "
                f"{_show_decimal(expected)}"
            )
        with _exact_decimal(total, expected, tolerance):
            difference = total - expected
            failed = abs(difference) > tolerance
        if failed:
            message = (
                f"{column} sums to {_show_decimal(total)} within "
                f"{group_by} {group!r}, {expected_words}: "
                f"{_show_decimal(abs(difference))} "
                f"{'more' if difference > 0 else 'less'} than "
                "expected"
            )
            if tolerance:
                message += f" (tolerance {_show_decimal(tolerance)})"
            message += _excluded_note(excluded, column)
            failures.append((
                message, _show_decimal(total), column, group,
                difference, expected,
            ))
    presence, presence_checks = _expected_group_failures(
        rule, set(groups), filtered, len(rows), ungroupable
    )
    failures += presence
    _report_group_failures(
                failures, violations, kind, severity, group_by
            )
    return len(groups) + presence_checks, skipped, filtered
