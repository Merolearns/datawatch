"""Aggregate rule evaluation (tracks FV, HJ).

Whole-file aggregate rules. Grouped rule evaluation and the
shared filter, column-total, and note helpers live in
cross_group.py (track HJ) and are re-exported here so existing
callers are unchanged. The group_unique branch lives in
cross_group_unique.py (track NZ) and is re-exported here.
The sum_equals branch lives in cross_aggregate_sum.py
(track QQ) and is re-exported here.
This leaf never imports cross_rules or engine; patch grouped
names on cross_group, and the group_unique name on
cross_group_unique, not here, for internal calls. The
sum_equals branch is the one exception: the evaluator below
calls it through the binding imported into this module, so
patch _evaluate_sum_equals here to intercept evaluation.
"""

from decimal import Decimal

from cross_aggregate_sum import _evaluate_sum_equals  # noqa: F401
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
from cross_group_unique import _evaluate_group_unique  # noqa: F401
from cross_rename import (  # noqa: F401
    _edit_distance,
    _normalize_group_name,
    group_names_look_alike,
    pair_group_renames,
)
from primitives import (
    _decimal_sum,  # noqa: F401
    _exact_decimal,
    _show_decimal,
    _violation,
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
        return _evaluate_group_unique(
            rule, rows, columns, headers, arrived, violations,
            severity,
        )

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

    return _evaluate_sum_equals(
        rule, rows, columns, arrived, column, total, excluded,
        filtered, filter_skipped, tolerance, severity, violations
    )
