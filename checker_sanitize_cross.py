"""Cross-rule and expected-list sanitizing for the free checker.

Moved verbatim from checker_sanitize (track OX): the whitelisted
key sets per cross-rule kind, plus the sanitizers that rebuild
cross-field rules and named expected lists from untrusted input.
This leaf is the canonical patch target for these names:
checker_sanitize re-exports them identically, and checker
re-exports them from checker_sanitize, but leaf-internal calls
resolve here. This module never imports checker_sanitize or
checker.
"""

import engine

_CROSS_RULE_KEYS = {
    "date_order": ("kind", "left", "right", "severity"),
    "compare": ("kind", "left", "op", "right", "tolerance", "severity"),
    "product": (
        "kind", "left", "right", "result",
        "tolerance", "relative_tolerance", "severity",
    ),
    "required_if": (
        "kind", "when_column", "when_value", "column", "severity",
    ),
    "sum_equals": (
        "kind", "column", "expected", "expected_column", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "balance": (
        "kind", "left", "right", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "total_band": (
        "kind", "column", "min", "max",
        "filter_column", "filter_values", "severity",
    ),
    "row_count_band": ("kind", "min_rows", "max_rows", "severity"),
    "group_unique": (
        "kind", "column", "group_by",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_sum_equals": (
        "kind", "column", "group_by", "expected", "expected_column",
        "tolerance", "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_count_band": (
        "kind", "group_by", "min_rows", "max_rows",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
}


def cross_rule_keys(kind):
    """Whitelisted keys for a cross-rule kind, or None if unknown."""
    return _CROSS_RULE_KEYS.get(kind)


def sanitize_expected_lists(raw):
    """Whitelisted named expected lists from untrusted input.

    Keeps only well-shaped name-to-values entries within the
    contract caps; anything else is dropped, and a rule that
    referenced a dropped list is dropped whole by
    sanitize_cross_rules rather than silently weakened.
    """
    if not isinstance(raw, dict):
        return {}
    lists = {}
    for name, values in list(raw.items())[:engine.MAX_EXPECTED_LISTS]:
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= engine.MAX_EXPECTED_LIST_NAME
            or name != name.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
            or engine.group_values_problem(values)
        ):
            continue
        lists[name] = list(values)
    return lists


def sanitize_cross_rules(raw_rules, column_names, list_names=None):
    """Whitelisted cross-field rules referencing kept columns only.

    Rules with an unknown kind, unknown columns, or nonsense values
    are dropped, matching how untrusted columns are handled; the
    surviving rules still go through engine.validate_contract with
    the rest of the contract. A grouped rule referencing a named
    expected list survives only when that list survived too
    (list_names); dropping just the reference would silently
    weaken the rule, so the rule drops whole.
    """
    if not isinstance(raw_rules, list):
        return []
    rules = []
    for raw in raw_rules[:engine.MAX_CROSS_RULES]:
        if not isinstance(raw, dict):
            continue
        keys = _CROSS_RULE_KEYS.get(raw.get("kind"))
        if keys is None:
            continue
        if (
            ("expected_groups" in raw or "expected_list" in raw
             or "strict_groups" in raw)
            and "expected_groups" not in keys
        ) or (
            raw.get("strict_groups") is True
            and not raw.get("expected_groups")
            and not raw.get("expected_list")
        ) or (
            raw.get("expected_groups") and raw.get("expected_list")
        ) or (
            raw.get("expected_list")
            and raw.get("expected_list") not in (list_names or set())
        ):
            # Stripping expected/strict data would silently
            # weaken the rule; drop it whole instead.
            continue
        rule = {
            key: raw.get(key)
            for key in keys
            if raw.get(key) is not None
            and (key != "severity" or raw.get(key) == "warning")
            and (key != "strict_groups" or raw.get(key) is True)
        }
        if any(
            name not in column_names
            for name in engine.cross_rule_columns(rule)
        ):
            continue
        rules.append(rule)
    return rules
