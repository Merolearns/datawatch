"""Cross-rule validation and descriptions (track FX).

Extracted verbatim from cross_rules.py: rule validation,
expected groups and rename pairing entry points, and plain
word rule descriptions. cross_rules re-exports every name
here so existing callers are unchanged. This leaf never
imports cross_rules or engine; patch names here, not on
cross_rules, to affect internal calls.
The row count and group count band checks moved to
cross_validation_count_bands (track OK).
The per-kind branch chain moved to
cross_validation_kinds (track QZ); the dispatcher here
calls it at the exact original position. The cross_core
constants below stay bound as retained namespace: they are
part of this module's importable surface, and the leaf
binds the same objects from cross_core.
"""

import json

from cross_core import (  # noqa: F401
    COMPARE_OPS,
    CROSS_RULE_KINDS,
    MAX_ALLOWED_VALUE,
    MAX_CROSS_RULES,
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
from cross_validation_helpers import (  # noqa: F401
    _require_numeric,
    _validate_aggregate_value,
    _validate_band,
    _validate_filter,
    _validate_tolerance,
)
from cross_validation_count_bands import (  # noqa: F401
    _validate_group_count_band,
    _validate_row_count_band,
)
from cross_validation_kinds import (  # noqa: F401
    _validate_rule_kind,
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
        _validate_rule_kind(rule, kind, names, types, columns)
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

