"""Group failure reporting and expected-group presence (track KZ).

Extracted verbatim from cross_group.py: the helpers that turn
grouped-rule failures into violations, the visible failure for a
filter that matched no rows, and expected-group presence checks.
cross_group re-exports every name here so existing callers are
unchanged. This leaf never imports cross_group, cross_aggregate,
cross_rules, or engine; patch these names here, not on
cross_group, for the calls inside this module.
"""

from cross_group_helpers import _filter_note  # noqa: F401
from cross_rename import pair_group_renames
from primitives import _violation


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
