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
(track FX) and are re-exported here.
"""

from decimal import Decimal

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


def _evaluate_cross_rules(
    rows, contract, resolved, violations, group_aliases=None
):
    """Run cross-field rules; returns (checks run, skipped operands).

    A row is judged only when every operand arrived, is non-blank,
    and passes its own type check. Blank and type-invalid operands
    already carry their column violation (required or type), so the
    cross-field rule stays silent instead of double-flagging the same
    cell; an optional blank simply cannot be judged. Operands that
    fail range, pattern, or allowed rules are still judged: their
    values are usable, and the relationship is a separate fact.
    Required-if is the one exception to the blank rule: a blank
    target is exactly what it flags, judged whenever the trigger
    cell is non-blank, by exact string match. A rule whose column
    is missing from the file is skipped whole: the missing-column
    violation already says what to fix. Cross-field violations are
    errors unless the rule carries warning severity; either way
    they count in the attributed column's stats, and errors count
    in the score and the bad-row split.

    Aggregate rules (sum, balance, bands) judge the whole file once,
    so each counts as one check and its violation is file-level
    (row None): no single row is blamed, the clean/bad split is
    untouched, and the verdict fails only when the rule severity is error. Sums follow
    spreadsheet SUM semantics: blank and type-invalid cells are
    excluded and counted in the returned skipped total, and the
    violation message discloses the exclusion. A sum rule whose
    total column holds no usable value fails visibly instead of
    skipping: a control that never ran must not look like a pass.
    Group-unique judges row by row like the
    column unique rule, scoped to each group value. Grouped
    aggregates (group sum, group count band) judge once per group
    present, so their check count is the number of groups.
    Filtered rules (whole-file and grouped) count only rows whose
    filter cell matches a listed value; rows that do not match
    are returned in the filtered total, disclosed separately from
    skipped cells, and zero matching rows fail visibly. An
    expected-group list adds one presence check per listed group
    whether it arrived or not, so a missing group is a violation
    and the denominator never shrinks when a group vanishes;
    strict mode adds one check per arrived unlisted group.
    """
    rules = contract.get("cross_rules") or []
    if not rules:
        return 0, 0, 0
    columns = {
        column["name"]: column
        for column in contract.get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    checks = 0
    skipped = 0
    filtered = 0
    base_violations = violations
    for index, rule in enumerate(rules):
        # Named expected lists resolve to values for judging; the
        # saved contract keeps the reference.
        rule = materialize_expected_list(contract, rule)
        # Rename-transition aliases: either name satisfies the
        # presence check for rules reading that list (or the one
        # embedded rule). Attached to the judging copy only; the
        # saved contract and its fingerprint never carry them.
        aliases = [
            (alias["old"], alias["new"])
            for alias in group_aliases or []
            if alias.get("group_by") == rule.get("group_by")
            and (
                alias.get("list_name") == rule.get("expected_list")
                if alias.get("list_name")
                else alias.get("rule_index") == index
                and not rule.get("expected_list")
            )
        ]
        if aliases:
            rule = dict(rule, _group_aliases=aliases)
        violations = _RuleViolations(
            base_violations, cross_rule_fingerprint(rule)
        )
        names = cross_rule_columns(rule)
        arrived = [resolved.get(name) for name in names]
        if any(header is None for header in arrived):
            # Expected groups flag by name even when the rule
            # cannot judge rows: an empty delivery, or the group
            # column missing from the header. Absence costs the
            # same presence checks however it arrives, so a
            # sender cannot dilute it by choosing the cheapest
            # representation. The missing-column violation, when
            # there is one, stays a separate fact.
            if (
                rule.get("kind") in GROUP_KINDS
                and rule.get("expected_groups")
                and resolved.get(rule.get("group_by")) is None
            ):
                severity = rule.get("severity")
                if severity not in SEVERITIES:
                    severity = "error"
                failures, presence = _expected_group_failures(
                    rule, set(), 0, 0
                )
                _report_group_failures(
                    failures, violations, rule["kind"], severity,
                    rule.get("group_by"),
                )
                checks += presence
            continue
        kind = rule["kind"]
        severity = rule.get("severity")
        if severity not in SEVERITIES:
            severity = "error"
        if kind in (
            "sum_equals", "balance", "total_band",
            "row_count_band", "group_unique",
            "group_sum_equals", "group_count_band",
        ):
            headers = dict(zip(names, arrived))
            judged, rule_skipped, rule_filtered = (
                _evaluate_aggregate_rule(
                    rule, rows, columns, headers, violations, severity
                )
            )
            checks += judged
            skipped += rule_skipped
            filtered += rule_filtered
            continue
        for row_idx, row in enumerate(rows):
            row_num = row_idx + 1
            values = [row.get(header, "") for header in arrived]
            if kind == "required_if":
                when_value, target = values
                if when_value == "":
                    continue
                checks += 1
                if when_value == rule["when_value"] and target == "":
                    violations.append(
                        _violation(
                            row_num,
                            names[1],
                            "required_if",
                            f"{names[1]} is required when "
                            f"{names[0]} is {rule['when_value']!r}",
                            target,
                            severity,
                        )
                    )
                continue
            if any(value == "" for value in values):
                continue
            if any(
                not type_is_valid(
                    value,
                    columns[name].get("type", "string"),
                    columns[name].get("date_format"),
                )
                for name, value in zip(names, values)
            ):
                continue
            checks += 1
            if kind == "date_order":
                left, right = (
                    parse_date(
                        value, columns[name].get("date_format")
                    )[0]
                    for name, value in zip(names, values)
                )
                if left > right:
                    violations.append(
                        _violation(
                            row_num,
                            names[1],
                            "date_order",
                            f"{names[1]} {values[1]} is before "
                            f"{names[0]} {values[0]}",
                            values[1],
                            severity,
                        )
                    )
            elif kind == "compare":
                left, right = (_decimal(value) for value in values)
                if left is None or right is None:
                    checks -= 1
                    continue
                tolerance = Decimal(str(rule.get("tolerance") or 0))
                op = rule["op"]
                with _exact_decimal(left, right, tolerance):
                    failed = (
                        (op == "lte" and left > right + tolerance)
                        or (op == "gte" and left < right - tolerance)
                        or (op == "eq" and abs(left - right) > tolerance)
                    )
                if failed:
                    words = {
                        "lte": "more than",
                        "gte": "less than",
                        "eq": "not equal to",
                    }[op]
                    message = (
                        f"{names[0]} {values[0]} is {words} "
                        f"{names[1]} {values[1]}"
                    )
                    if tolerance:
                        message += (
                            f" (tolerance {_show_decimal(tolerance)})"
                        )
                    violations.append(
                        _violation(
                            row_num, names[0], "compare", message,
                            values[0], severity,
                        )
                    )
            elif kind == "product":
                left, right, result = (
                    _decimal(value) for value in values
                )
                if left is None or right is None or result is None:
                    checks -= 1
                    continue
                tolerance = Decimal(str(rule.get("tolerance") or 0))
                relative = Decimal(
                    str(rule.get("relative_tolerance") or 0)
                )
                with _exact_decimal(
                    left, right, result, tolerance, relative
                ):
                    expected = left * right
                    allowed = tolerance + relative * abs(expected)
                    failed = abs(result - expected) > allowed
                if failed:
                    message = (
                        f"{names[0]} {values[0]} x {names[1]} "
                        f"{values[1]} is {_show_decimal(expected)}, "
                        f"not {names[2]} {values[2]}"
                    )
                    if allowed:
                        message += (
                            f" (tolerance {_show_decimal(allowed)})"
                        )
                    violations.append(
                        _violation(
                            row_num,
                            names[2],
                            "product",
                            message,
                            values[2],
                            severity,
                        )
                    )
    return checks, skipped, filtered


