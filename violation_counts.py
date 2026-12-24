"""Violation counting and run metadata for the validation engine.

Track MN engine split: ViolationCounts, violation_metadata, and the
MAX_VIOLATIONS retention cap live here; engine re-exports them so
every existing caller is unchanged. Patch the moved names here, not
on engine: rebinding them on engine does not affect the counting
internals in this module. This module stays the canonical patch
point for counting behavior.

Track OZ split: the violation_metadata rebuild body moved to the
violation_metadata leaf module. The public name below is a thin
wrapper that passes this module's current ViolationCounts to the
leaf at call time, so patching ViolationCounts or MAX_VIOLATIONS
here governs the rebuild exactly as before, and the wrapper keeps
this module as its __module__ and pickle home.
"""

from collections import Counter

import violation_metadata as _violation_metadata_leaf
from contract_validation import shorten
from cross_rules import SEVERITIES

MAX_VIOLATIONS = 5_000


class ViolationCounts:
    """Exact violation aggregates, split by severity.

    Errors and warnings are counted separately. Only error rows are
    bad rows; a row whose only problems are warnings stays in the
    clean export and is listed under warning_rows instead.
    Acknowledged warnings (the owner has accepted that warning group
    for now) are still listed and grouped, marked acknowledged, but
    they are not part of the warnings count that drives badges,
    alerts, digest totals, or the score: they weigh zero. The
    acknowledged count is reported separately so the exclusion is
    always disclosed next to the numbers it affects.
    """

    def __init__(self, acknowledged=None):
        # Optional matcher (column, rule, value, group, group_by)
        # -> bool marking
        # warning violations the owner has acknowledged.
        self._acknowledged_matcher = acknowledged
        self._retained_errors = []
        self._retained_warnings = []
        self._retained_acknowledged = []
        self.groups = Counter()
        self.columns = Counter()
        self.column_warnings = Counter()
        self.column_acknowledged = Counter()
        self.bad_rows = set()
        self.warning_row_counts = Counter()
        self.acknowledged_row_counts = Counter()
        self.total = 0
        self.errors = 0
        self.warnings = 0
        self.acknowledged_warnings = 0

    def append(self, violation):
        row, column, rule = (violation.get(key) for key in ("row", "column", "rule"))
        severity = violation.get("severity")
        if severity not in SEVERITIES:
            severity = "error"
            violation["severity"] = severity
        acknowledged = severity == "warning" and (
            bool(violation.get("acknowledged"))
            or (
                self._acknowledged_matcher is not None
                and self._acknowledged_matcher(
                    column, rule, violation.get("value"),
                    violation.get("group"),
                    violation.get("group_by"),
                    violation.get("rule_fingerprint"),
                    violation.get("deviation"),
                    row,
                    violation.get("expected"),
                )
            )
        )
        if acknowledged:
            violation["acknowledged"] = True
        else:
            violation.pop("acknowledged", None)
        self.total += 1
        self.groups[
            column, rule, severity, acknowledged,
            violation.get("group"), violation.get("group_by"),
        ] += 1
        self.columns[column] += 1
        if acknowledged:
            self.acknowledged_warnings += 1
            self.column_acknowledged[column] += 1
            if row is not None:
                self.acknowledged_row_counts[row] += 1
        elif severity == "warning":
            self.warnings += 1
            self.column_warnings[column] += 1
            if row is not None:
                self.warning_row_counts[row] += 1
        else:
            self.errors += 1
            if row is not None:
                self.bad_rows.add(row)
        retained = (
            self._retained_acknowledged
            if acknowledged
            else self._retained_warnings
            if severity == "warning"
            else self._retained_errors
        )
        if len(retained) < MAX_VIOLATIONS:
            violation["message"] = shorten(violation.get("message"))
            violation["value"] = shorten(violation.get("value"))
            retained.append(violation)

    def reallocate_acknowledged(self, demoted, promoted):
        """Move aggregate-cap credit between acknowledgements.

        The matcher streams in validation order, so the aggregate
        cap first credits whoever validates first. Finalize
        reassigns credit fairly (reviewed volume reserved,
        headroom shared by growth); this moves the exact counts,
        groups, row lists, and retained flags to match. Keys are
        (column, rule, group, group_by, row).
        """
        def move(key, was_acknowledged):
            column, rule, group, group_by, row = key
            old = (column, rule, "warning", was_acknowledged,
                   group, group_by)
            new = (column, rule, "warning", not was_acknowledged,
                   group, group_by)
            self.groups[old] -= 1
            if self.groups[old] <= 0:
                del self.groups[old]
            self.groups[new] += 1
            if was_acknowledged:
                self.acknowledged_warnings -= 1
                self.warnings += 1
                self.column_acknowledged[column] -= 1
                self.column_warnings[column] += 1
                if row is not None:
                    self.acknowledged_row_counts[row] -= 1
                    self.warning_row_counts[row] += 1
                bucket = self._retained_acknowledged
            else:
                self.warnings -= 1
                self.acknowledged_warnings += 1
                self.column_warnings[column] -= 1
                self.column_acknowledged[column] += 1
                if row is not None:
                    self.warning_row_counts[row] -= 1
                    self.acknowledged_row_counts[row] += 1
                bucket = self._retained_warnings
            for violation in bucket:
                if (
                    violation.get("column") == column
                    and violation.get("rule") == rule
                    and violation.get("group") == group
                    and violation.get("group_by") == group_by
                    and violation.get("row") == row
                    and bool(violation.get("acknowledged"))
                    == was_acknowledged
                ):
                    if was_acknowledged:
                        violation.pop("acknowledged", None)
                    else:
                        violation["acknowledged"] = True
                    break

        for key in demoted:
            move(key, True)
        for key in promoted:
            move(key, False)

    @property
    def retained(self):
        # Priority when the shared cap binds: errors first, then
        # unacknowledged warnings, then acknowledged warnings, so
        # neither a warning flood nor an acknowledged group can
        # hide actionable violations from the stored list, the run
        # page, or exports. Counts and groups are full-scan exact
        # regardless of what is retained.
        merged = self._retained_errors[:MAX_VIOLATIONS]
        merged += self._retained_warnings[: MAX_VIOLATIONS - len(merged)]
        merged += self._retained_acknowledged[
            : MAX_VIOLATIONS - len(merged)
        ]
        return merged

    def result(self):
        retained = self.retained
        return {
            "violations": retained,
            "violations_total": self.total,
            "violations_truncated": self.total > len(retained),
            "violations_summary": [
                {
                    "column": column,
                    "rule": rule,
                    "severity": severity,
                    "count": count,
                    **({"acknowledged": True} if acknowledged else {}),
                    **(
                        {"group": group, "group_by": group_by}
                        if group is not None else {}
                    ),
                }
                for (
                    column, rule, severity, acknowledged,
                    group, group_by,
                ), count in self.groups.most_common()
            ],
            "bad_rows": sorted(self.bad_rows),
            "warning_rows": sorted(
                row for row, count
                in self.warning_row_counts.items() if count > 0
            ),
            "acknowledged_warning_rows": sorted(
                row for row, count
                in self.acknowledged_row_counts.items() if count > 0
            ),
        }


def violation_metadata(result):
    """Read exact metadata, with a fallback for pre-migration runs.

    Thin wrapper over the violation_metadata leaf module (track
    OZ): it passes this module's current ViolationCounts at call
    time, so patching ViolationCounts or MAX_VIOLATIONS here still
    governs the rebuild, and it calls the leaf through its module
    object, so patching the leaf function intercepts this wrapper.
    """
    return _violation_metadata_leaf.violation_metadata(
        result, ViolationCounts
    )
