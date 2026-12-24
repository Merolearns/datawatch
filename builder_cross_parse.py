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
The per-kind rule construction moved to
builder_cross_parse_kinds.py in track RF; builder_cross_parse
re-exports the builder identically and resolves it through its
own module globals.
Pinned by tests/test_builder_cross_parse_mi.py.
"""

import engine

from builder_cross_options import (  # noqa: F401  (re-exported)
    _attach_rule_options,
    _form_field,
    _form_lines,
    _form_tolerance,
)

from builder_cross_parse_kinds import (  # noqa: F401  (re-exported)
    _build_cross_rule,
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
        rule, error = _build_cross_rule(
            kind, i, field, tolerance,
            lefts=lefts, ops=ops, rights=rights, results=results,
            tolerances=tolerances, relatives=relatives,
            when_values=when_values, expecteds=expecteds,
            minimums=minimums, maximums=maximums,
        )
        if error is not None:
            return None, error
        error = _attach_rule_options(
            rule, i, filter_columns, filter_values, expected_groups,
            expected_lists, strict_groups, rule_severities,
        )
        if error is not None:
            return None, error
        rules.append(rule)
    return rules, None
