"""Track ES: cross-field rules extracted from engine."""

import cross_rules
import engine

NAMES = [
    "COMPARE_OPS", "CROSS_RULE_KINDS", "FILTERABLE_KINDS",
    "GROUP_KINDS", "MAX_AGGREGATE_VALUE", "MAX_ALLOWED_VALUE",
    "MAX_CROSS_RULES", "MAX_EXPECTED_GROUPS",
    "MAX_EXPECTED_LISTS", "MAX_EXPECTED_LIST_NAME",
    "MAX_FILTER_VALUES", "MAX_TOLERANCE", "SEVERITIES",
    "_ISO_DATE", "_RuleViolations", "_SLASH_DATE",
    "_band_words", "_column_total", "_comparable", "_decimal",
    "_decimal_sum", "_describe_cross_rule", "_edit_distance",
    "_evaluate_aggregate_rule", "_evaluate_cross_rules",
    "_evaluate_group_rule", "_exact_decimal", "_excluded_note",
    "_expected_group_failures", "_expected_group_words",
    "_filter_note", "_filter_words", "_filtered_rows",
    "_group_rows", "_normalize_group_name",
    "_report_group_failures", "_require_numeric",
    "_semantic_cross_rule", "_semantic_number", "_show_decimal",
    "_show_rule_number", "_summary_groups",
    "_validate_aggregate_value", "_validate_band",
    "_validate_cross_rules", "_validate_expected_groups",
    "_validate_expected_lists", "_validate_filter",
    "_validate_tolerance", "_violation", "_zero_filter_failure",
    "cross_rule_columns", "cross_rule_fingerprint",
    "describe_cross_rule", "expected_group_renames",
    "expected_group_values", "group_names_look_alike",
    "group_values_problem", "materialize_expected_list",
    "pair_group_renames", "parse_date", "type_is_valid",
]


def test_reexport_identity():
    for name in NAMES:
        assert getattr(engine, name) is getattr(
            cross_rules, name), name


def test_constants():
    assert engine.MAX_CROSS_RULES == 20
    assert "sum_equals" in engine.CROSS_RULE_KINDS
    assert engine.SEVERITIES == frozenset(("error", "warning"))


def test_cross_rule_round_trip_through_engine():
    contract = {
        "columns": [
            {"name": "a", "type": "integer"},
            {"name": "b", "type": "integer"},
        ],
        "cross_rules": [
            {"kind": "compare", "left": "a", "op": "lte",
             "right": "b"},
        ],
    }
    engine.validate_contract(contract)
    bad = engine.validate([{"a": "2", "b": "1"}], contract)
    good = engine.validate([{"a": "1", "b": "2"}], contract)
    assert bad["score"] < 100
    assert good["score"] == 100


def test_aggregate_round_trip_through_engine():
    contract = {
        "columns": [{"name": "amount", "type": "number"}],
        "cross_rules": [
            {"kind": "sum_equals", "column": "amount",
             "expected": 10},
        ],
    }
    engine.validate_contract(contract)
    result = engine.validate(
        [{"amount": "4"}, {"amount": "6"}], contract)
    assert result["score"] == 100
    assert engine.describe_cross_rule(
        contract["cross_rules"][0], contract)


def test_exact_decimal_context_restores_on_error():
    from decimal import Decimal, getcontext

    before = getcontext().prec
    try:
        with cross_rules._exact_decimal(Decimal(1)):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert getcontext().prec == before
    with cross_rules._exact_decimal(Decimal(1)):
        with cross_rules._exact_decimal(Decimal(2)):
            pass


def test_no_pickle_or_star_surface():
    # None of the moved names is persisted or queued; the
    # only class, _RuleViolations, is an in-process tally.
    # engine defines no __all__, so there is no star-import
    # surface to preserve beyond the identity pins above.
    assert not hasattr(engine, "__all__")
