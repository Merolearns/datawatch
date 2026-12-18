"""Cross-rule builder row builders (track JJ).

Extracted verbatim from builder_cross_forms.py: the rule
row normalizer and the rejected-form prefill builder. Leaf
module: imports only engine, never builder_cross_forms,
builder_forms, builder_routes, or app. builder_cross_forms
re-exports every name below identically, so existing
callers are unchanged. Patch target for these helpers is
builder_rule_rows. Pinned by
tests/test_builder_rule_rows_jj.py.
"""

import engine


def _rule_rows(rules):
    """Normalize contract cross-field rules to builder row shape."""
    rows = []
    for rule in rules or []:
        if not isinstance(rule, dict):
            continue
        kind = rule.get("kind") or ""
        if kind == "sum_equals" and rule.get("expected_column"):
            kind = "sum_equals_column"
        if kind == "group_sum_equals" and rule.get("expected_column"):
            kind = "group_sum_equals_column"
        rows.append(
            {
                "kind": kind,
                "left": (
                    rule.get("left")
                    or rule.get("when_column")
                    or rule.get("column")
                    or rule.get("group_by")
                    or ""
                ),
                "op": rule.get("op") or "lte",
                "right": (
                    rule.get("right")
                    or rule.get("group_by")
                    or (
                        rule.get("expected_column")
                        if kind == "sum_equals_column"
                        else None
                    )
                    or rule.get("column")
                    or ""
                ),
                "result": (
                    rule.get("result")
                    or (
                        rule.get("expected_column")
                        if kind == "group_sum_equals_column"
                        else None
                    )
                    or ""
                ),
                "tolerance": (
                    rule["tolerance"]
                    if rule.get("tolerance") is not None
                    else ""
                ),
                "relative_tolerance": (
                    rule["relative_tolerance"]
                    if rule.get("relative_tolerance") is not None
                    else ""
                ),
                "when_value": rule.get("when_value") or "",
                "expected": (
                    rule["expected"]
                    if rule.get("expected") is not None
                    else ""
                ),
                "min": (
                    rule["min"]
                    if rule.get("min") is not None
                    else rule.get("min_rows", "")
                ),
                "max": (
                    rule["max"]
                    if rule.get("max") is not None
                    else rule.get("max_rows", "")
                ),
                "severity": (
                    "warning" if rule.get("severity") == "warning"
                    else "error"
                ),
                "filter_column": rule.get("filter_column") or "",
                "filter_values": "\n".join(
                    rule.get("filter_values") or []
                ),
                "expected_groups": "\n".join(
                    rule.get("expected_groups") or []
                ),
                "expected_list": rule.get("expected_list") or "",
                "strict_groups": (
                    "yes" if rule.get("strict_groups") else ""
                ),
            }
        )
    return rows


def _builder_rule_prefill(form):
    """Rebuild cross-field rule rows from a rejected form."""
    kinds = form.getlist("rule_kind")[:engine.MAX_CROSS_RULES + 1]
    lefts = form.getlist("rule_left")
    ops = form.getlist("rule_op")
    rights = form.getlist("rule_right")
    results = form.getlist("rule_result")
    tolerances = form.getlist("rule_tolerance")
    relatives = form.getlist("rule_relative_tolerance")
    when_values = form.getlist("rule_when_value")
    expecteds = form.getlist("rule_expected")
    minimums = form.getlist("rule_min")
    maximums = form.getlist("rule_max")
    rule_severities = form.getlist("rule_severity")
    filter_columns = form.getlist("rule_filter_column")
    filter_values = form.getlist("rule_filter_values")
    expected_groups = form.getlist("rule_expected_groups")
    expected_lists = form.getlist("rule_expected_list")
    strict_groups = form.getlist("rule_strict_groups")

    def field(values, i, limit=engine.MAX_COLUMN_NAME):
        return values[i][:limit] if i < len(values) else ""

    rows = []
    for i, kind in enumerate(kinds):
        if kind not in engine.CROSS_RULE_KINDS and kind not in (
            "sum_equals_column", "group_sum_equals_column",
        ):
            continue
        rows.append(
            {
                "kind": kind,
                "left": field(lefts, i),
                "op": ops[i] if i < len(ops) and ops[i] in engine.COMPARE_OPS else "lte",
                "right": field(rights, i),
                "result": field(results, i),
                "tolerance": field(tolerances, i, engine.MAX_LIMIT),
                "relative_tolerance": field(relatives, i, engine.MAX_LIMIT),
                "when_value": field(when_values, i, engine.MAX_ALLOWED_VALUE),
                "expected": field(expecteds, i, engine.MAX_LIMIT),
                "min": field(minimums, i, engine.MAX_LIMIT),
                "max": field(maximums, i, engine.MAX_LIMIT),
                "severity": (
                    "warning"
                    if i < len(rule_severities)
                    and rule_severities[i].strip() == "warning"
                    else "error"
                ),
                "filter_column": field(filter_columns, i),
                "filter_values": field(
                    filter_values,
                    i,
                    engine.MAX_FILTER_VALUES
                    * (engine.MAX_ALLOWED_VALUE + 2),
                ),
                "expected_groups": field(
                    expected_groups,
                    i,
                    engine.MAX_EXPECTED_GROUPS
                    * (engine.MAX_ALLOWED_VALUE + 2),
                ),
                "expected_list": field(
                    expected_lists, i, engine.MAX_EXPECTED_LIST_NAME
                ),
                "strict_groups": (
                    "yes"
                    if i < len(strict_groups)
                    and strict_groups[i].strip() == "yes"
                    else ""
                ),
            }
        )
    return rows
