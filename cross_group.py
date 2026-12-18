"""Grouped cross-rule evaluation (track HJ).

Extracted verbatim from cross_aggregate.py: grouped aggregate
rules, expected-group presence, and group failure reporting.
The filter, column-total, grouping, and note helpers grouped
and whole-file aggregate rules share live in
cross_group_helpers.py (track JM) and are re-exported here.
cross_aggregate re-exports every name here so existing callers
are unchanged. This leaf never imports cross_aggregate,
cross_rules, or engine; patch grouped and helper names here,
not on cross_aggregate or cross_group_helpers, for the
resident calls in this module.
"""

from decimal import Decimal

from cross_group_helpers import (  # noqa: F401
    _column_total,
    _excluded_note,
    _filter_note,
    _filtered_rows,
    _group_rows,
)
from cross_rename import pair_group_renames
from primitives import (
    _decimal,
    _exact_decimal,
    _show_decimal,
    _violation,
    type_is_valid,
)


def _report_group_failures(
    failures, violations, kind, severity, group_by=None
):
    """Append one violation per failing group.

    Each failure is (message, value, attributed column, group),
    with optional fifth and sixth elements: the numeric deviation
    and the expected total it is measured from.
    Counts
    stay exact against the per-group check count; the retained
    violation cap bounds the listed rows, with truncation
    disclosed on the result.
    """
    for failure in failures:
        message, value, attributed, group = failure[:4]
        deviation = failure[4] if len(failure) > 4 else None
        expected = failure[5] if len(failure) > 5 else None
        violations.append(
            _violation(
                None, attributed, kind, message, value, severity,
                group=group,
                group_by=group_by if group is not None else None,
                deviation=deviation,
                expected=expected,
            )
        )


def _zero_filter_failure(rule, kind, attributed, violations, severity):
    """Visible failure when a filter matches no rows at all.

    Zero matching rows means the control never ran; balance would
    pass 0 = 0 and a band containing zero would pass, so a dead or
    mistyped filter fails visibly on every filtered kind.
    """
    violations.append(
        _violation(
            None,
            attributed,
            kind,
            "No rows matched the filter "
            f"({rule['filter_column']} is "
            f"{' or '.join(repr(v) for v in rule['filter_values'])}"
            "), so this check could not run; check the filter "
            "spelling (matching is exact, including "
            "capitalization) or whether this delivery should "
            "contain matching rows",
            None,
            severity,
        )
    )


def _expected_group_failures(
    rule, present, filtered, matched, ungroupable=0
):
    """Presence failures for expected and strict-unlisted groups.

    Returns (failures, checks). Each expected group adds one
    presence check, present or missing, so the denominator does
    not shrink when a group vanishes; a listed group with zero
    counted rows is a violation naming the group. In strict mode
    each arrived group outside the list adds one check and one
    violation; present groups are still judged normally by the
    rule itself either way. A rename-transition alias pair (old,
    new) in rule["_group_aliases"] counts as one logical group:
    either name present satisfies presence, neither present is
    one failure naming both.
    """
    expected = rule.get("expected_groups") or []
    if not expected:
        return [], 0
    group_by = rule["group_by"]
    failures = []
    checks = 0
    aliases = {}
    for pair in rule.get("_group_aliases") or []:
        old, new = pair
        if (
            old in expected and new in expected and old != new
            and old not in aliases and new not in aliases
        ):
            aliases[old] = new
            aliases[new] = old
    def satisfied(group):
        return group in present or aliases.get(group) in present
    missing = [group for group in expected if not satisfied(group)]
    unexpected = [group for group in present if group not in set(expected)]
    # A missing group beside a look-alike arrival reads as a rename
    # or typo, not two unrelated facts. Pair them in the message;
    # accepting the rename stays the owner's explicit action.
    renames = pair_group_renames(missing, unexpected)
    counted_pairs = set()
    for group in expected:
        partner = aliases.get(group)
        if partner is not None:
            pair = frozenset((group, partner))
            if pair in counted_pairs:
                continue
            counted_pairs.add(pair)
            checks += 1
            if not satisfied(group):
                message = (
                    f"{group_by} {group!r} or {partner!r} is "
                    "expected in every delivery but no rows for "
                    "either name were counted in this file"
                    f"{_filter_note(rule, filtered, matched)}"
                )
                if group in renames:
                    message += (
                        f"; {renames[group]!r} arrived instead and "
                        "looks like a rename or typo of it"
                    )
                if ungroupable:
                    rows_word = "row" if ungroupable == 1 else "rows"
                    message += (
                        f"; {ungroupable} {rows_word} had a blank or "
                        f"invalid {group_by} and could not be checked"
                    )
                failures.append((message, group, group_by, group))
            continue
        checks += 1
        if group not in present:
            message = (
                f"{group_by} {group!r} is expected in every "
                "delivery but no rows for it were counted in "
                f"this file{_filter_note(rule, filtered, matched)}"
            )
            if group in renames:
                message += (
                    f"; {renames[group]!r} arrived instead and "
                    "looks like a rename or typo of it"
                )
            if ungroupable:
                rows_word = "row" if ungroupable == 1 else "rows"
                message += (
                    f"; {ungroupable} {rows_word} had a blank or "
                    f"invalid {group_by} and could not be checked"
                )
            failures.append((message, group, group_by, group))
    if rule.get("strict_groups"):
        listed = set(expected)
        for group in sorted(present):
            if group not in listed:
                checks += 1
                failures.append((
                    f"{group_by} {group!r} arrived but is not in "
                    "the expected group list",
                    group,
                    group_by,
                    group,
                ))
    return failures, checks


def _evaluate_group_rule(rule, rows, columns, headers, violations, severity):
    """Grouped aggregate: one check per group present in the file.

    group_sum_equals sums a numeric column within each group and
    compares it with a constant every group must reach, or with a
    subtotal column repeating each group's expected sum on its
    rows. A subtotal column that disagrees with itself inside a
    group, or is blank or invalid on every row of the group, fails
    that group visibly instead of skipping it. group_count_band
    judges how many rows each group carries. An optional filter
    counts only matching rows, with the same skipped/filtered
    accounting and zero-match visible failure as whole-file
    aggregates. An expected-group list adds one presence check
    per listed group: a listed group with zero counted rows is a
    violation naming it, and strict mode also flags arrived
    groups outside the list. The check count covers every group
    judged plus every presence check.
    """
    kind = rule["kind"]
    group_by = rule["group_by"]
    attributed = (
        group_by if kind == "group_count_band" else rule["column"]
    )
    matched, filtered, filter_skipped = _filtered_rows(
        rule, rows, columns, headers
    )
    rows = [row for _, row in matched]
    if rule.get("filter_column") is not None and not rows:
        failures, checks = _expected_group_failures(
            rule, set(), filtered, 0
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, filter_skipped, filtered
        _zero_filter_failure(rule, kind, attributed, violations, severity)
        return 1, filter_skipped, filtered
    groups, ungroupable = _group_rows(
        rows, headers[group_by], columns[group_by]
    )
    skipped = ungroupable + filter_skipped
    if not groups:
        # A control that judged nothing must not look like a pass.
        # With an expected list, every listed group is missing and
        # each is named; without one, one check, one failure.
        failures, checks = _expected_group_failures(
            rule, set(), filtered, len(rows), ungroupable
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, skipped, filtered
        violations.append(
            _violation(
                None,
                attributed,
                kind,
                f"No {group_by} groups could be judged, so this "
                "grouped check could not run; every group cell "
                "was blank or invalid, or the file has no rows",
                None,
                severity,
            )
        )
        return 1, skipped, filtered
    failures = []
    if kind == "group_count_band":
        low, high = rule.get("min_rows"), rule.get("max_rows")
        for group in sorted(groups):
            count = len(groups[group])
            if low is not None and count < low:
                failures.append((
                    f"{group_by} {group!r} has {count} "
                    f"{'row' if count == 1 else 'rows'}, below the "
                    f"expected minimum of {low} rows per group",
                    str(count),
                    group_by,
                    group,
                ))
            elif high is not None and count > high:
                failures.append((
                    f"{group_by} {group!r} has {count} rows, above "
                    f"the expected maximum of {high} rows per group",
                    str(count),
                    group_by,
                    group,
                ))
        presence, presence_checks = _expected_group_failures(
            rule, set(groups), filtered, len(rows), ungroupable
        )
        failures += presence
        _report_group_failures(
                failures, violations, kind, severity, group_by
            )
        return len(groups) + presence_checks, skipped, filtered

    column = rule["column"]
    expected_column = rule.get("expected_column")
    tolerance = Decimal(str(rule.get("tolerance") or 0))
    for group in sorted(groups):
        group_rows = groups[group]
        total, excluded = _column_total(
            group_rows,
            headers[column],
            columns[column].get("type", "string"),
        )
        skipped += excluded
        if expected_column is None:
            expected = Decimal(str(rule["expected"]))
            expected_words = f"expected {_show_decimal(expected)}"
        else:
            totals = set()
            for row in group_rows:
                value = row.get(headers[expected_column], "")
                if value == "" or not type_is_valid(
                    value,
                    columns[expected_column].get("type", "string"),
                ):
                    continue
                number = _decimal(value)
                if number is not None:
                    totals.add(number.normalize())
            if not totals:
                failures.append((
                    f"{expected_column} is blank or invalid on "
                    f"every {group_by} {group!r} row, so that "
                    f"group's {column} subtotal could not be checked",
                    None,
                    expected_column,
                    group,
                ))
                continue
            if len(totals) > 1:
                shown = ", ".join(
                    _show_decimal(value)
                    for value in sorted(totals)[:3]
                )
                failures.append((
                    f"{expected_column} must hold one subtotal for "
                    f"{group_by} {group!r}, but it has "
                    f"{len(totals)} different values ({shown})",
                    None,
                    expected_column,
                    group,
                ))
                continue
            expected = totals.pop()
            expected_words = (
                f"expected the {expected_column} subtotal "
                f"{_show_decimal(expected)}"
            )
        with _exact_decimal(total, expected, tolerance):
            difference = total - expected
            failed = abs(difference) > tolerance
        if failed:
            message = (
                f"{column} sums to {_show_decimal(total)} within "
                f"{group_by} {group!r}, {expected_words}: "
                f"{_show_decimal(abs(difference))} "
                f"{'more' if difference > 0 else 'less'} than "
                "expected"
            )
            if tolerance:
                message += f" (tolerance {_show_decimal(tolerance)})"
            message += _excluded_note(excluded, column)
            failures.append((
                message, _show_decimal(total), column, group,
                difference, expected,
            ))
    presence, presence_checks = _expected_group_failures(
        rule, set(groups), filtered, len(rows), ungroupable
    )
    failures += presence
    _report_group_failures(
                failures, violations, kind, severity, group_by
            )
    return len(groups) + presence_checks, skipped, filtered
