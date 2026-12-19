"""Cross-field and aggregate contract rules (track ES).

Extracted verbatim from engine.py: rule validation, expected
groups and rename pairing, rule descriptions, and evaluation.
engine re-exports every name here so existing callers are
unchanged. Constants live in cross_core.py (track FU) and are
re-exported here.
Generic primitives live in primitives.py (track EU) and are
re-exported here too. Aggregate evaluation lives in
cross_aggregate.py (track FV) and is re-exported here.
Validation and descriptions live in cross_validation.py
(track FX) and are re-exported here. Rule evaluation lives in
cross_evaluate.py (track LN) and is re-exported here.
"""

import primitives  # noqa: F401
from primitives import (  # noqa: F401
    _ISO_DATE,
    _SLASH_DATE,
    _comparable,
    _decimal,
    _decimal_sum,
    _exact_decimal,
    _semantic_number,
    _show_decimal,
    _show_rule_number,
    _violation,
    parse_date,
    type_is_valid,
)
from cross_core import (  # noqa: F401
    COMPARE_OPS,
    CROSS_RULE_KINDS,
    FILTERABLE_KINDS,
    GROUP_KINDS,
    MAX_AGGREGATE_VALUE,
    MAX_ALLOWED_VALUE,
    MAX_CROSS_RULES,
    MAX_EXPECTED_GROUPS,
    MAX_EXPECTED_LISTS,
    MAX_EXPECTED_LIST_NAME,
    MAX_FILTER_VALUES,
    MAX_TOLERANCE,
    SEVERITIES,
    _RuleViolations,
    _semantic_cross_rule,
    cross_rule_columns,
    cross_rule_fingerprint,
    expected_group_values,
    materialize_expected_list,
)
from cross_aggregate import (  # noqa: F401
    _column_total,
    _edit_distance,
    _evaluate_aggregate_rule,
    _evaluate_group_rule,
    _excluded_note,
    _expected_group_failures,
    _filter_note,
    _filtered_rows,
    _group_rows,
    _normalize_group_name,
    _report_group_failures,
    _zero_filter_failure,
    group_names_look_alike,
    pair_group_renames,
)


from cross_validation import (  # noqa: F401
    _band_words,
    _describe_cross_rule,
    _expected_group_words,
    _filter_words,
    _require_numeric,
    _summary_groups,
    _validate_aggregate_value,
    _validate_band,
    _validate_cross_rules,
    _validate_expected_groups,
    _validate_expected_lists,
    _validate_filter,
    _validate_tolerance,
    describe_cross_rule,
    expected_group_renames,
    group_values_problem,
)
from cross_evaluate import _evaluate_cross_rules  # noqa: F401
