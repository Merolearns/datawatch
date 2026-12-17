"""Cross-rule builder form helpers (track HD).

Extracted verbatim from builder_forms.py: cross-rule form
parsing and the rule row/prefill builders. Leaf module:
imports only math and engine, never builder_forms,
builder_routes, or app. builder_forms re-exports every name
below identically, so existing callers are unchanged.
Patch target for these helpers is builder_cross_forms.
Pinned by tests/test_builder_cross_forms_hd.py.
"""

import math

import engine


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

    def field(values, i):
        return values[i].strip() if i < len(values) else ""

    def lines(values, i):
        # One value per line, so values containing commas work.
        if i >= len(values):
            return []
        return [
            value.strip()
            for value in values[i].splitlines()
            if value.strip()
        ]

    def tolerance(values, i, label):
        raw = field(values, i)
        if not raw:
            return None, None
        try:
            number = float(raw)
        except ValueError:
            return None, f"Cross-field rule {label} must be a number."
        if not math.isfinite(number):
            return None, f"Cross-field rule {label} must be a finite number."
        return number, None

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
        # Optional row filter on aggregate and grouped rules:
        # count only rows whose filter column matches one of the
        # typed values, one per line so commas in values work.
        filter_column = field(filter_columns, i)
        values = lines(filter_values, i)
        if filter_column or values:
            if rule["kind"] not in engine.FILTERABLE_KINDS:
                return None, (
                    "Only sum, balance, total band, and grouped "
                    "rules can count filtered rows; clear the "
                    "filter fields on this rule."
                )
            if not filter_column or not values:
                return None, (
                    "A filtered rule needs both a filter column "
                    "and the values that count, or neither."
                )
            rule["filter_column"] = filter_column
            rule["filter_values"] = values
        # Optional expected groups on grouped rules: groups that
        # must arrive every delivery, one per line; strict mode
        # also flags arrived groups outside the list.
        groups = lines(expected_groups, i)
        list_name = field(expected_lists, i)
        strict = field(strict_groups, i)
        if groups or list_name or strict:
            if rule["kind"] not in engine.GROUP_KINDS:
                return None, (
                    "Only grouped rules can expect named groups; "
                    "clear the expected groups on this rule."
                )
            if strict not in ("", "yes"):
                return None, "Strict groups is on or off."
            if groups and list_name:
                return None, (
                    "A grouped rule takes its expected groups from "
                    "one place: the typed list or a named list, "
                    "not both. Clear one of them."
                )
            if strict == "yes" and not groups and not list_name:
                return None, (
                    "Strict groups needs the expected group list "
                    "it compares against, one group per line, or "
                    "a named list."
                )
            if groups:
                rule["expected_groups"] = groups
            if list_name:
                rule["expected_list"] = list_name
            if strict == "yes":
                rule["strict_groups"] = True
        severity = field(rule_severities, i)
        if severity == "warning":
            rule["severity"] = "warning"
        elif severity not in ("", "error"):
            return None, (
                "Cross-field rule severity must be error or warning."
            )
        rules.append(rule)
    return rules, None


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
