"""Row-wise cross-field rule evaluation (track PF).

Extracted verbatim from cross_evaluate.py: the per-row judging
loop for the row-wise rule kinds (required_if, date_order,
compare, product). The driver in cross_evaluate keeps the
contract walk, the expected-group absence handling, and the
aggregate dispatch, and calls _evaluate_row_rules for each
row-wise rule; it returns the number of checks run. Decimal
arithmetic stays exact through the shared primitives helpers,
unchanged. cross_evaluate re-exports _evaluate_row_rules so
existing callers are unchanged. Patch cross_row_rules for
row-rule behavior; cross_evaluate keeps the re-export for
compatibility. The driver in cross_evaluate calls the name
bound in its own module, so patching the leaf alone does not
intercept driver calls; patch cross_evaluate._evaluate_row_rules
for that. The leaf mutates the violations list it is given only
by appending, which is what the driver's fingerprinting wrapper
intercepts.
"""

from decimal import Decimal

from primitives import (  # noqa: F401
    _decimal,
    _exact_decimal,
    _show_decimal,
    _violation,
    parse_date,
    type_is_valid,
)


def _evaluate_row_rules(
    rule, rows, columns, names, arrived, violations, severity
):
    """Judge one row-wise rule over every row; returns checks run.

    A row is judged only when every operand arrived, is non-blank,
    and passes its own type check; blank and type-invalid operands
    already carry their column violation, so the rule stays silent
    instead of double-flagging the same cell. Required-if is the
    one exception: a blank target is exactly what it flags, judged
    whenever the trigger cell is non-blank, by exact string match.
    Compare and product operands that do not parse as numbers hand
    their check back, so an unjudgeable row never inflates the
    count.
    """
    kind = rule["kind"]
    checks = 0
    for row_idx, row in enumerate(rows):
        row_num = row_idx + 1
        values = [row.get(header, "") for header in arrived]
        if kind == "required_if":
            when_value, target = values
            if when_value == "":
                continue
            checks += 1
            if when_value == rule["when_value"] and target == "":
                violations.append(
                    _violation(
                        row_num,
                        names[1],
                        "required_if",
                        f"{names[1]} is required when "
                        f"{names[0]} is {rule['when_value']!r}",
                        target,
                        severity,
                    )
                )
            continue
        if any(value == "" for value in values):
            continue
        if any(
            not type_is_valid(
                value,
                columns[name].get("type", "string"),
                columns[name].get("date_format"),
            )
            for name, value in zip(names, values)
        ):
            continue
        checks += 1
        if kind == "date_order":
            left, right = (
                parse_date(
                    value, columns[name].get("date_format")
                )[0]
                for name, value in zip(names, values)
            )
            if left > right:
                violations.append(
                    _violation(
                        row_num,
                        names[1],
                        "date_order",
                        f"{names[1]} {values[1]} is before "
                        f"{names[0]} {values[0]}",
                        values[1],
                        severity,
                    )
                )
        elif kind == "compare":
            left, right = (_decimal(value) for value in values)
            if left is None or right is None:
                checks -= 1
                continue
            tolerance = Decimal(str(rule.get("tolerance") or 0))
            op = rule["op"]
            with _exact_decimal(left, right, tolerance):
                failed = (
                    (op == "lte" and left > right + tolerance)
                    or (op == "gte" and left < right - tolerance)
                    or (op == "eq" and abs(left - right) > tolerance)
                )
            if failed:
                words = {
                    "lte": "more than",
                    "gte": "less than",
                    "eq": "not equal to",
                }[op]
                message = (
                    f"{names[0]} {values[0]} is {words} "
                    f"{names[1]} {values[1]}"
                )
                if tolerance:
                    message += (
                        f" (tolerance {_show_decimal(tolerance)})"
                    )
                violations.append(
                    _violation(
                        row_num, names[0], "compare", message,
                        values[0], severity,
                    )
                )
        elif kind == "product":
            left, right, result = (
                _decimal(value) for value in values
            )
            if left is None or right is None or result is None:
                checks -= 1
                continue
            tolerance = Decimal(str(rule.get("tolerance") or 0))
            relative = Decimal(
                str(rule.get("relative_tolerance") or 0)
            )
            with _exact_decimal(
                left, right, result, tolerance, relative
            ):
                expected = left * right
                allowed = tolerance + relative * abs(expected)
                failed = abs(result - expected) > allowed
            if failed:
                message = (
                    f"{names[0]} {values[0]} x {names[1]} "
                    f"{values[1]} is {_show_decimal(expected)}, "
                    f"not {names[2]} {values[2]}"
                )
                if allowed:
                    message += (
                        f" (tolerance {_show_decimal(allowed)})"
                    )
                violations.append(
                    _violation(
                        row_num,
                        names[2],
                        "product",
                        message,
                        values[2],
                        severity,
                    )
                )
    return checks
