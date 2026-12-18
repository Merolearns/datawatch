"""Cross-rule validation and descriptions (track FX).

Extracted verbatim from cross_rules.py: rule validation,
expected groups and rename pairing entry points, and plain
word rule descriptions. cross_rules re-exports every name
here so existing callers are unchanged. This leaf never
imports cross_rules or engine; patch names here, not on
cross_rules, to affect internal calls.
"""

import json
import math

import parser_caps
from cross_core import (
    COMPARE_OPS,
    CROSS_RULE_KINDS,
    FILTERABLE_KINDS,
    MAX_AGGREGATE_VALUE,
    MAX_ALLOWED_VALUE,
    MAX_CROSS_RULES,
    MAX_FILTER_VALUES,
    MAX_TOLERANCE,
    SEVERITIES,
    cross_rule_columns,
)
from expected_groups import (  # noqa: F401
    _validate_expected_groups,
    _validate_expected_lists,
    expected_group_renames,
    group_values_problem,
)
from cross_descriptions import (  # noqa: F401
    _band_words,
    _describe_cross_rule,
    _expected_group_words,
    _filter_words,
    _summary_groups,
    describe_cross_rule,
)


def _validate_tolerance(rule, key, maximum):
    value = rule.get(key)
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or value > maximum
    ):
        raise ValueError(
            f"Cross-field rule {key} must be a number from 0 to {maximum:g}."
        )


def _require_numeric(types, names, label):
    for name in names:
        if types[name] not in ("integer", "number"):
            raise ValueError(
                f"{label} needs numeric columns; "
                f"{name!r} is {types[name]}."
            )


def _validate_aggregate_value(rule, key):
    value = rule.get(key)
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or abs(value) > MAX_AGGREGATE_VALUE
    ):
        raise ValueError(
            f"Cross-field rule {key} must be a number from "
            f"-{MAX_AGGREGATE_VALUE:g} to {MAX_AGGREGATE_VALUE:g}."
        )


def _validate_band(rule, low_key, high_key, label):
    _validate_aggregate_value(rule, low_key)
    _validate_aggregate_value(rule, high_key)
    if rule.get(low_key) is None and rule.get(high_key) is None:
        raise ValueError(
            f"A {label.lower()} needs a minimum, a maximum, or both."
        )
    if (
        rule.get(low_key) is not None
        and rule.get(high_key) is not None
        and rule[low_key] > rule[high_key]
    ):
        raise ValueError(f"{label} minimum is above its maximum.")


def _validate_filter(rule, columns):
    """Optional row filter on aggregate and grouped rules.

    filter_column plus filter_values: only rows whose filter cell
    exactly matches one of the values count toward the aggregate.
    A value outside the filter column's allowed list is dead on
    arrival (no clean row can match), so it is rejected at save
    like a required-if trigger.
    """
    kind = rule.get("kind")
    filter_column = rule.get("filter_column")
    filter_values = rule.get("filter_values")
    if filter_column is None and filter_values is None:
        return
    if kind not in FILTERABLE_KINDS:
        raise ValueError(
            "Only sum, balance, total band, and grouped rules can "
            "count filtered rows."
        )
    if (filter_column is None) != (filter_values is None):
        raise ValueError(
            "A filtered rule needs both a filter column and the "
            "values that count."
        )
    if (
        not isinstance(filter_values, list)
        or not 1 <= len(filter_values) <= MAX_FILTER_VALUES
        or any(
            not isinstance(value, str)
            or not value
            or value != value.strip()
            or "\n" in value
            or "\r" in value
            or len(value) > MAX_ALLOWED_VALUE
            for value in filter_values
        )
        or len(set(filter_values)) != len(filter_values)
    ):
        raise ValueError(
            f"Filter values must be 1 to {MAX_FILTER_VALUES} "
            f"different values of 1 to {MAX_ALLOWED_VALUE} "
            "characters, with no leading or trailing spaces or "
            "line breaks."
        )
    allowed = next(
        (
            column.get("allowed")
            for column in columns
            if isinstance(column, dict)
            and column.get("name") == filter_column
        ),
        None,
    )
    if allowed:
        dead = [v for v in filter_values if v not in allowed]
        if dead:
            raise ValueError(
                f"Filter value {dead[0]!r} is not one of "
                f"{filter_column!r}'s allowed values, so no clean "
                "row could ever count."
            )


def _validate_cross_rules(contract, columns):
    rules = contract.get("cross_rules")
    if rules is None:
        return
    if not isinstance(rules, list) or len(rules) > MAX_CROSS_RULES:
        raise ValueError(
            f"A contract can have up to {MAX_CROSS_RULES} cross-field rules."
        )
    types = {
        column["name"]: column.get("type", "string")
        for column in columns
        if isinstance(column, dict) and isinstance(column.get("name"), str)
    }
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("Invalid cross-field rule.")
        kind = rule.get("kind")
        if kind not in CROSS_RULE_KINDS:
            raise ValueError(
                "Cross-field rule kind must be date_order, compare, "
                "product, required_if, sum_equals, balance, "
                "total_band, row_count_band, group_unique, "
                "group_sum_equals, or group_count_band."
            )
        if rule.get("severity") is not None and rule["severity"] not in SEVERITIES:
            raise ValueError(
                "Cross-field rule severity must be error or warning."
            )
        names = cross_rule_columns(rule)
        for name in names:
            if not isinstance(name, str) or name not in types:
                raise ValueError(
                    f"Cross-field rule references unknown column {name!r}."
                )
        _validate_filter(rule, columns)
        _validate_expected_groups(rule, columns, contract)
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
            for key in ("min_rows", "max_rows"):
                value = rule.get(key)
                if value is None:
                    continue
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= parser_caps.MAX_ROWS
                ):
                    raise ValueError(
                        f"Row count rule {key} must be a whole "
                        f"number from 0 to {parser_caps.MAX_ROWS:,}."
                    )
            if rule.get("min_rows") is None and rule.get("max_rows") is None:
                raise ValueError(
                    "A row count rule needs a minimum, a maximum, "
                    "or both."
                )
            if rule.get("min_rows") == 0 and rule.get("max_rows") is None:
                raise ValueError(
                    "A row count minimum of 0 checks nothing; give a "
                    "real minimum or a maximum."
                )
            if (
                rule.get("min_rows") is not None
                and rule.get("max_rows") is not None
                and rule["min_rows"] > rule["max_rows"]
            ):
                raise ValueError(
                    "Row count rule minimum is above its maximum."
                )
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
            for key in ("min_rows", "max_rows"):
                value = rule.get(key)
                if value is None:
                    continue
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= parser_caps.MAX_ROWS
                ):
                    raise ValueError(
                        f"Group count rule {key} must be a whole "
                        f"number from 0 to {parser_caps.MAX_ROWS:,}."
                    )
            if rule.get("min_rows") is None and rule.get("max_rows") is None:
                raise ValueError(
                    "A group count rule needs a minimum, a maximum, "
                    "or both."
                )
            if rule.get("min_rows") == 0 and rule.get("max_rows") is None:
                raise ValueError(
                    "A group count minimum of 0 checks nothing; "
                    "give a real minimum or a maximum."
                )
            if (
                rule.get("min_rows") is not None
                and rule.get("max_rows") is not None
                and rule["min_rows"] > rule["max_rows"]
            ):
                raise ValueError(
                    "Group count rule minimum is above its maximum."
                )
        marker = json.dumps(
            {
                key: int(value)
                if isinstance(value, float) and value.is_integer()
                else value
                for key, value in rule.items()
            },
            sort_keys=True,
            default=str,
        )
        if marker in seen:
            raise ValueError("The same cross-field rule is listed twice.")
        seen.add(marker)

