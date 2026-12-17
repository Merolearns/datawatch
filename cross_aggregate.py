"""Aggregate rule evaluation (tracks FV, HJ).

Whole-file aggregate rules. Grouped rule evaluation and the
shared filter, column-total, and note helpers live in
cross_group.py (track HJ) and are re-exported here so existing
callers are unchanged. This leaf never imports cross_rules or
engine; patch grouped names on cross_group, not here, for
internal calls.
"""

from decimal import Decimal

from cross_core import cross_rule_columns
from cross_group import (  # noqa: F401
    _column_total,
    _evaluate_group_rule,
    _excluded_note,
    _expected_group_failures,
    _filter_note,
    _filtered_rows,
    _group_rows,
    _report_group_failures,
    _zero_filter_failure,
)
from cross_rename import (  # noqa: F401
    _edit_distance,
    _normalize_group_name,
    group_names_look_alike,
    pair_group_renames,
)
from primitives import (
    _decimal,
    _decimal_sum,  # noqa: F401
    _exact_decimal,
    _show_decimal,
    _violation,
    type_is_valid,
)


def _evaluate_aggregate_rule(
    rule, rows, columns, headers, violations, severity="error"
):
    """One aggregate or group rule.

    Returns (checks, skipped, filtered): checks judged, operand
    cells excluded as blank or invalid, and rows excluded by the
    rule's filter. Grouped rules judge once per group present.
    """
    arrived = [headers[name] for name in cross_rule_columns(rule)]
    kind = rule["kind"]
    if kind == "row_count_band":
        count = len(rows)
        low, high = rule.get("min_rows"), rule.get("max_rows")
        message = None
        if low is not None and count < low:
            message = (
                f"File has {count} {'row' if count == 1 else 'rows'}, "
                f"below the expected minimum of {low} rows"
            )
        elif high is not None and count > high:
            message = (
                f"File has {count} rows, above the expected "
                f"maximum of {high} rows"
            )
        if message:
            violations.append(
                _violation(
                    None, None, "row_count_band", message,
                    str(count), severity,
                )
            )
        return 1, 0, 0
    if kind == "group_unique":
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

    if kind in ("group_sum_equals", "group_count_band"):
        return _evaluate_group_rule(
            rule, rows, columns, headers, violations, severity
        )

    matched, filtered, filter_skipped = _filtered_rows(
        rule, rows, columns, headers
    )
    rows = [row for _, row in matched]
    if rule.get("filter_column") is not None and not rows:
        attributed = (
            rule["left"] if kind == "balance" else rule["column"]
        )
        _zero_filter_failure(rule, kind, attributed, violations, severity)
        return 1, filter_skipped, filtered
    tolerance = Decimal(str(rule.get("tolerance") or 0))
    if kind == "balance":
        left, right = rule["left"], rule["right"]
        left_total, left_excluded = _column_total(
            rows, arrived[0], columns[left].get("type", "string")
        )
        right_total, right_excluded = _column_total(
            rows, arrived[1], columns[right].get("type", "string")
        )
        with _exact_decimal(left_total, right_total, tolerance):
            difference = left_total - right_total
            failed = abs(difference) > tolerance
        if failed:
            message = (
                f"{left} sums to {_show_decimal(left_total)}, "
                f"{right} sums to {_show_decimal(right_total)}: "
                f"{left} is {_show_decimal(abs(difference))} "
                f"{'more' if difference > 0 else 'less'} than {right}"
            )
            if tolerance:
                message += f" (tolerance {_show_decimal(tolerance)})"
            message += _excluded_note(left_excluded, left)
            message += _excluded_note(right_excluded, right)
            message += _filter_note(rule, filtered, len(rows))
            violations.append(
                _violation(
                    None, left, "balance", message,
                    _show_decimal(left_total),
                    severity,
                    deviation=difference,
                    expected=right_total,
                )
            )
        return 1, left_excluded + right_excluded + filter_skipped, filtered

    column = rule["column"]
    total, excluded = _column_total(
        rows, arrived[0], columns[column].get("type", "string")
    )
    if kind == "total_band":
        low = (
            Decimal(str(rule["min"])) if rule.get("min") is not None
            else None
        )
        high = (
            Decimal(str(rule["max"])) if rule.get("max") is not None
            else None
        )
        message = None
        deviation = None
        expected = None
        if low is not None and total < low:
            expected = low
            with _exact_decimal(total, low):
                deviation = total - low
            message = (
                f"{column} sums to {_show_decimal(total)}, below "
                f"the expected minimum {_show_decimal(low)}"
            )
        elif high is not None and total > high:
            expected = high
            with _exact_decimal(total, high):
                deviation = total - high
            message = (
                f"{column} sums to {_show_decimal(total)}, above "
                f"the expected maximum {_show_decimal(high)}"
            )
        if message:
            message += _excluded_note(excluded, column)
            message += _filter_note(rule, filtered, len(rows))
            violations.append(
                _violation(
                    None, column, "total_band", message,
                    _show_decimal(total),
                    severity,
                    deviation=deviation,
                    expected=expected,
                )
            )
        return 1, excluded + filter_skipped, filtered

    # sum_equals: a constant total, or a column holding the total on
    # every row (the header-total pattern). The total column must
    # agree with itself before it can judge the sum.
    expected_column = rule.get("expected_column")
    if expected_column is None:
        expected = Decimal(str(rule["expected"]))
        expected_words = f"expected {_show_decimal(expected)}"
    else:
        totals = set()
        for row in rows:
            value = row.get(arrived[1], "")
            if value == "" or not type_is_valid(
                value, columns[expected_column].get("type", "string")
            ):
                continue
            number = _decimal(value)
            if number is not None:
                totals.add(number.normalize())
        if not totals:
            violations.append(
                _violation(
                    None,
                    expected_column,
                    "sum_equals",
                    f"{expected_column} is blank or invalid on every "
                    f"row, so the {column} total could not be "
                    f"checked{_filter_note(rule, filtered, len(rows))}",
                    None,
                    severity,
                )
            )
            return 1, excluded + filter_skipped, filtered
        if len(totals) > 1:
            shown = ", ".join(
                _show_decimal(value) for value in sorted(totals)[:3]
            )
            violations.append(
                _violation(
                    None,
                    expected_column,
                    "sum_equals",
                    f"{expected_column} must hold one total for the "
                    f"whole file, but it has {len(totals)} different "
                    f"values ({shown})",
                    None,
                    severity,
                )
            )
            return 1, excluded + filter_skipped, filtered
        expected = totals.pop()
        expected_words = (
            f"expected the {expected_column} total "
            f"{_show_decimal(expected)}"
        )
    with _exact_decimal(total, expected, tolerance):
        difference = total - expected
        failed = abs(difference) > tolerance
    if failed:
        message = (
            f"{column} sums to {_show_decimal(total)}, "
            f"{expected_words}: {_show_decimal(abs(difference))} "
            f"{'more' if difference > 0 else 'less'} than expected"
        )
        if tolerance:
            message += f" (tolerance {_show_decimal(tolerance)})"
        message += _excluded_note(excluded, column)
        message += _filter_note(rule, filtered, len(rows))
        violations.append(
            _violation(
                None, column, "sum_equals", message,
                _show_decimal(total), severity,
                deviation=difference,
                expected=expected,
            )
        )
    return 1, excluded + filter_skipped, filtered
