"""Sum-equals aggregate rule evaluation (track QQ).

Extracted verbatim from cross_aggregate.py: the sum_equals branch
of the aggregate rule evaluator, covering the constant-total form
and the header-total form where one column holds the total on
every row. cross_aggregate re-exports the name here so existing
callers are unchanged. This leaf never imports cross_aggregate.
The aggregate evaluator calls this name through the binding it
imported into cross_aggregate, so patch
cross_aggregate._evaluate_sum_equals to intercept evaluation;
patch the name here for direct leaf callers only.
Arithmetic stays exact Decimal throughout: totals are compared
under the exact-decimal context and deviations are exact.
"""

from decimal import Decimal

from cross_group import _excluded_note, _filter_note
from primitives import (
    _decimal,
    _exact_decimal,
    _show_decimal,
    _violation,
    type_is_valid,
)


def _evaluate_sum_equals(
    rule, rows, columns, arrived, column, total, excluded,
    filtered, filter_skipped, tolerance, severity, violations
):
    """The sum_equals branch of one aggregate rule.

    Returns (checks, skipped, filtered): checks judged, operand
    cells excluded as blank or invalid, and rows excluded by the
    rule's filter.
    """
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
