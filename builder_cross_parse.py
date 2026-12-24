"""Cross-rule builder form parsing (track MI).

Extracted verbatim from builder_cross_forms.py: the
cross-field rule form parser. Leaf module: imports only
engine and builder_cross_options, never builder_cross_forms,
builder_forms, builder_routes, or app. builder_cross_forms
re-exports the parser identically, so existing callers are
unchanged. Patch target for the parser is builder_cross_parse.
The shared form field readers and the per-rule option
attachment moved to builder_cross_options.py in track OD;
builder_cross_parse re-exports them identically. The option
attachment resolves the readers through builder_cross_options;
the parser resolves them through its own module globals.
Pinned by tests/test_builder_cross_parse_mi.py.
"""

import engine

from builder_cross_options import (  # noqa: F401  (re-exported)
    _attach_rule_options,
    _form_field,
    _form_lines,
    _form_tolerance,
)


def _parse_cross_rules_form(form):
    """Cross-field rules from the builder form. Returns (rules, error).

    One form row per rule; blank-kind rows are the spare row and are
    skipped. Column references and type fit are judged by
    engine.validate_contract with the rest of the contract, so a rule
    pointing at a renamed column fails with a plain message.
    """
    kinds = form.getlist("rule_kind")
    if len(kinds) > engine.MAX_CROSS_RULES + 1:
        return None, (
            f"A contract can have up to {engine.MAX_CROSS_RULES} "
            "cross-field rules."
        )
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

    field = _form_field
    tolerance = _form_tolerance

    rules = []
    for i, raw_kind in enumerate(kinds):
        kind = raw_kind.strip()
        if not kind:
            # The spare row has column pickers prefilled, so typed
            # fields are the signal a rule was started and abandoned.
            # Never drop it quietly: the owner would believe a rule
            # exists that does not.
            if (
                field(tolerances, i)
                or field(relatives, i)
                or field(when_values, i)
                or field(expecteds, i)
                or field(minimums, i)
                or field(maximums, i)
                or field(filter_values, i)
                or field(expected_groups, i)
                or field(expected_lists, i)
                or field(strict_groups, i) == "yes"
                or field(rule_severities, i) == "warning"
            ):
                return None, (
                    "One cross-field rule row is unfinished: pick its "
                    "kind, or clear its numbers and trigger value."
                )
            continue
        # sum_equals_column and group_sum_equals_column are the
        # builder's spellings of sum rules whose expected total or
        # subtotal lives in another column.
        if kind not in engine.CROSS_RULE_KINDS and kind not in (
            "sum_equals_column", "group_sum_equals_column",
        ):
            return None, "Pick a cross-field rule kind from the list."
        left = field(lefts, i)
        right = field(rights, i)
        if kind == "date_order":
            rule = {"kind": kind, "left": left, "right": right}
        elif kind == "compare":
            rule = {
                "kind": kind,
                "left": left,
                "op": field(ops, i),
                "right": right,
            }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
        elif kind == "product":
            rule = {
                "kind": kind,
                "left": left,
                "right": right,
                "result": field(results, i),
            }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
            value, error = tolerance(
                relatives, i, "relative tolerance"
            )
            if error:
                return None, error
            if value is not None:
                rule["relative_tolerance"] = value
        elif kind == "required_if":
            rule = {
                "kind": kind,
                "when_column": left,
                "when_value": field(when_values, i),
                "column": right,
            }
        elif kind in ("sum_equals", "sum_equals_column", "balance"):
            if kind == "balance":
                rule = {"kind": kind, "left": left, "right": right}
            elif kind == "sum_equals_column":
                rule = {
                    "kind": "sum_equals",
                    "column": left,
                    "expected_column": right,
                }
            else:
                value, error = tolerance(expecteds, i, "expected total")
                if error:
                    return None, error
                if value is None:
                    return None, (
                        "A sum rule needs its expected total; type it, "
                        "or pick the sum-equals-total-column kind."
                    )
                rule = {
                    "kind": "sum_equals",
                    "column": left,
                    "expected": value,
                }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
        elif kind == "total_band":
            rule = {"kind": kind, "column": left}
            for values, key, label in (
                (minimums, "min", "minimum"),
                (maximums, "max", "maximum"),
            ):
                value, error = tolerance(values, i, label)
                if error:
                    return None, error
                if value is not None:
                    rule[key] = value
        elif kind == "row_count_band":
            rule = {"kind": kind}
            for values, key, label in (
                (minimums, "min_rows", "minimum rows"),
                (maximums, "max_rows", "maximum rows"),
            ):
                raw = field(values, i)
                if not raw:
                    continue
                try:
                    rule[key] = int(raw)
                except ValueError:
                    return None, (
                        f"Cross-field rule {label} must be a whole "
                        "number."
                    )
        elif kind == "group_unique":
            rule = {"kind": kind, "column": left, "group_by": right}
        elif kind in ("group_sum_equals", "group_sum_equals_column"):
            if kind == "group_sum_equals_column":
                rule = {
                    "kind": "group_sum_equals",
                    "column": left,
                    "group_by": right,
                    "expected_column": field(results, i),
                }
            else:
                value, error = tolerance(expecteds, i, "expected subtotal")
                if error:
                    return None, error
                if value is None:
                    return None, (
                        "A group sum rule needs the subtotal every "
                        "group must reach; type it, or pick the "
                        "group-sum-to-subtotal-column kind."
                    )
                rule = {
                    "kind": "group_sum_equals",
                    "column": left,
                    "group_by": right,
                    "expected": value,
                }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
        else:  # group_count_band
            rule = {"kind": kind, "group_by": left}
            for values, key, label in (
                (minimums, "min_rows", "minimum rows per group"),
                (maximums, "max_rows", "maximum rows per group"),
            ):
                raw = field(values, i)
                if not raw:
                    continue
                try:
                    rule[key] = int(raw)
                except ValueError:
                    return None, (
                        f"Cross-field rule {label} must be a whole "
                        "number."
                    )
        error = _attach_rule_options(
            rule, i, filter_columns, filter_values, expected_groups,
            expected_lists, strict_groups, rule_severities,
        )
        if error is not None:
            return None, error
        rules.append(rule)
    return rules, None
