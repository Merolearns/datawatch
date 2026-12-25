"""Acknowledgement credit reallocation for violation counting.

Track RX split: the reallocate_acknowledged body moved here from
violation_counts. It operates entirely on the ViolationCounts
instance passed in: it reads no module-level state of its own, and
in particular it never reads MAX_VIOLATIONS, so the documented
split-brain patching asymmetry for that cap is untouched by this
move. violation_counts stays the canonical patch point for counting
behavior: the class method there is a thin delegate that passes the
instance to this function through this module object at call time,
so patching this function intercepts the method, and the method
keeps violation_counts as its __module__ and pickle home. This
module never imports violation_counts.
"""


def reallocate_acknowledged(counts, demoted, promoted):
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
        counts.groups[old] -= 1
        if counts.groups[old] <= 0:
            del counts.groups[old]
        counts.groups[new] += 1
        if was_acknowledged:
            counts.acknowledged_warnings -= 1
            counts.warnings += 1
            counts.column_acknowledged[column] -= 1
            counts.column_warnings[column] += 1
            if row is not None:
                counts.acknowledged_row_counts[row] -= 1
                counts.warning_row_counts[row] += 1
            bucket = counts._retained_acknowledged
        else:
            counts.warnings -= 1
            counts.acknowledged_warnings += 1
            counts.column_warnings[column] -= 1
            counts.column_acknowledged[column] += 1
            if row is not None:
                counts.warning_row_counts[row] -= 1
                counts.acknowledged_row_counts[row] += 1
            bucket = counts._retained_warnings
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
