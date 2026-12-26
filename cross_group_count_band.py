"""Per-group row-count band evaluation (track TG).

Extracted from cross_group.py: the group_count_band branch of
_evaluate_group_rule, judging how many rows each group carries
against the rule's minimum and maximum per group, plus the
expected-group presence checks that close every grouped kind.
cross_group re-exports the moved name so existing callers are
unchanged. The two failure helpers are resolved through the
cross_group module object at call time, because cross_group is
the documented patch target for the helper names its resident
calls use: patch cross_group._expected_group_failures or
cross_group._report_group_failures and this leaf follows.
Symmetrically, patching cross_group._evaluate_group_count_band
governs the resident evaluator, which resolves its own import
binding at call time; patching this leaf's own attribute does
not rebind cross_group. Patch this leaf for the band body
itself. Pickles: no application module uses pickle at runtime
(verified by repository search; pickle appears only in tests,
in process), so no function pickles persist across a deploy.
The moved function pickles under this leaf path, which did not
exist before; the branch was previously inline inside
_evaluate_group_rule, so no old-path pickle applies.
"""


def _evaluate_group_count_band(
    rule, groups, filtered, row_count, ungroupable, violations,
    severity,
):
    """Judge each group's row count against the rule's band.

    Returns the check count: one per group judged plus one per
    expected-group presence check. Failures are reported into
    violations in sorted group order, presence failures last.
    """
    kind = rule["kind"]
    group_by = rule["group_by"]
    failures = []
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
    presence, presence_checks = (
        _cross_group._expected_group_failures(
            rule, set(groups), filtered, row_count, ungroupable
        )
    )
    failures += presence
    _cross_group._report_group_failures(
        failures, violations, kind, severity, group_by
    )
    return len(groups) + presence_checks


# Resolved at call time through the cross_group module object so
# patches on cross_group govern this leaf, per the docstring
# above. This import sits after the function definitions and
# must not be moved above them: cross_group imports this leaf at
# its own top, so the leaf's names must exist before the cycle
# closes.
import cross_group as _cross_group  # noqa: E402
