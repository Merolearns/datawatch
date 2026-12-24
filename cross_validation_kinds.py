"""Per-kind cross-rule validation (track QZ).

Extracted from cross_validation.py: the kind-specific
branch chain of _validate_cross_rules (date_order, compare,
product, required_if, sum_equals, balance, total_band,
row_count_band, group_unique, group_sum_equals, and
group_count_band checks). cross_validation re-exports
_validate_rule_kind identically and its dispatcher calls it
at the exact original position, so existing callers are
unchanged. The leaf binds the shared constants from
cross_core and the tolerance, numeric, aggregate-value, and
band helpers from cross_validation_helpers, their canonical
homes; patch those homes, or this leaf, for direct leaf
behavior. The two count-band checks are the deliberate
exception: they resolve through the cross_validation module
object at call time, so patching
cross_validation._validate_row_count_band or
cross_validation._validate_group_count_band still governs
the dispatcher exactly as before this split (the track OK
dispatcher seam). The cross_validation import sits after
the function definition for that reason and must not be
reordered. The moved function pickles under this leaf path;
old-path pickles resolve through the cross_validation
re-export.
"""

from cross_core import (  # noqa: F401
    COMPARE_OPS,
    MAX_ALLOWED_VALUE,
    MAX_TOLERANCE,
)
from cross_validation_helpers import (  # noqa: F401
    _require_numeric,
    _validate_aggregate_value,
    _validate_band,
    _validate_tolerance,
)


def _validate_rule_kind(rule, kind, names, types, columns):
    if kind == "date_order":
        left, right = names
        if left == right:
            raise ValueError(
                "A date order rule needs two different columns."
            )
        for name in names:
            if types[name] != "date":
                raise ValueError(
                    f"Date order rule needs date columns; "
                    f"{name!r} is {types[name]}."
                )
    elif kind == "compare":
        left, right = names
        if left == right:
            raise ValueError(
                "A compare rule needs two different columns."
            )
        if rule.get("op") not in COMPARE_OPS:
            raise ValueError(
                "Compare rule op must be lte, gte, or eq."
            )
        for name in names:
            if types[name] not in ("integer", "number"):
                raise ValueError(
                    f"Compare rule needs numeric columns; "
                    f"{name!r} is {types[name]}."
                )
        _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
    elif kind == "product":
        left, right, result = names
        if result in (left, right):
            raise ValueError(
                "A product rule result must be a different column "
                "from its two factors."
            )
        for name in names:
            if types[name] not in ("integer", "number"):
                raise ValueError(
                    f"Product rule needs numeric columns; "
                    f"{name!r} is {types[name]}."
                )
        _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
        _validate_tolerance(rule, "relative_tolerance", 1)
    elif kind == "required_if":
        when_column, column = names
        if when_column == column:
            raise ValueError(
                "A required-if rule needs two different columns."
            )
        value = rule.get("when_value")
        if (
            not isinstance(value, str)
            or not value
            or len(value) > MAX_ALLOWED_VALUE
        ):
            raise ValueError(
                "Required-if rule needs a trigger value of 1 to "
                f"{MAX_ALLOWED_VALUE} characters."
            )
        allowed = next(
            (
                column.get("allowed")
                for column in columns
                if isinstance(column, dict)
                and column.get("name") == when_column
            ),
            None,
        )
        if allowed and value not in allowed:
            raise ValueError(
                f"Required-if trigger {value!r} is not one of "
                f"{when_column!r}'s allowed values, so the rule "
                "could never fire on a clean row."
            )
    elif kind == "sum_equals":
        _require_numeric(
            types,
            [name for name in names
             if name != rule.get("filter_column")],
            "Sum rule",
        )
        expected = rule.get("expected")
        expected_column = rule.get("expected_column")
        if (expected is None) == (expected_column is None):
            raise ValueError(
                "A sum rule needs exactly one expected total: a "
                "number, or a column holding the total."
            )
        if expected is not None:
            _validate_aggregate_value(rule, "expected")
        elif expected_column == rule.get("column"):
            raise ValueError(
                "A sum rule total column must be a different "
                "column from the one being summed."
            )
        _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
    elif kind == "balance":
        left, right = rule.get("left"), rule.get("right")
        if left == right:
            raise ValueError(
                "A balance rule needs two different columns."
            )
        _require_numeric(types, [left, right], "Balance rule")
        _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
    elif kind == "total_band":
        _require_numeric(
            types, [rule.get("column")], "Total band rule"
        )
        _validate_band(rule, "min", "max", "Total band rule")
    elif kind == "row_count_band":
        _cross_validation._validate_row_count_band(rule)
    elif kind == "group_unique":
        column, group_by = rule.get("column"), rule.get("group_by")
        if column == group_by:
            raise ValueError(
                "A group-unique rule needs two different columns."
            )
    elif kind == "group_sum_equals":
        column, group_by = rule.get("column"), rule.get("group_by")
        if column == group_by:
            raise ValueError(
                "A group sum rule needs two different columns "
                "for the summed values and the group."
            )
        numeric = [column]
        if rule.get("expected_column") is not None:
            numeric.append(rule["expected_column"])
        _require_numeric(types, numeric, "Group sum rule")
        expected = rule.get("expected")
        expected_column = rule.get("expected_column")
        if (expected is None) == (expected_column is None):
            raise ValueError(
                "A group sum rule needs exactly one expected "
                "subtotal: a number every group must reach, or "
                "a column holding each group's subtotal."
            )
        if expected is not None:
            _validate_aggregate_value(rule, "expected")
        elif expected_column in (column, group_by):
            raise ValueError(
                "A group sum subtotal column must be different "
                "from the summed column and the group column."
            )
        _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
    elif kind == "group_count_band":
        _cross_validation._validate_group_count_band(rule)


import cross_validation as _cross_validation  # noqa: E402
