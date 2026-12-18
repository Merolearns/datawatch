"""Cross-rule validation helpers (track KA).

Extracted verbatim from cross_validation.py: tolerance,
numeric-column, aggregate-value, band, and filter checks
used by _validate_cross_rules. cross_validation re-exports
every name here so existing callers are unchanged. This
leaf never imports cross_validation, cross_rules or
engine; patch names here, not on cross_validation, to
affect internal calls.
"""

import math

from cross_core import (
    FILTERABLE_KINDS,
    MAX_AGGREGATE_VALUE,
    MAX_ALLOWED_VALUE,
    MAX_FILTER_VALUES,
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


