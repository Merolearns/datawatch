"""Shared helpers for grouped and whole-file aggregate rules (track JM).

Extracted verbatim from cross_group.py: column totals, filter
matching, group bucketing, and the exclusion and filter notes
grouped and whole-file aggregate rules share. cross_group
re-exports every name here so existing callers are unchanged.
This leaf never imports cross_group, cross_aggregate,
cross_rules, or engine. None of the five helpers calls
another, so patch a helper name on the module whose code
calls it (cross_group for grouped calls, cross_aggregate
for whole-file calls), not here.
"""

from primitives import _decimal, _decimal_sum, type_is_valid


def _column_total(rows, header, col_type):
    """Sum one numeric column the way a spreadsheet SUM does.

    Blank and type-invalid cells are excluded, never guessed at;
    their own required or type violations already flag them. Returns
    (total, excluded) so the caller can disclose the exclusion
    instead of presenting a partial sum as the whole story.
    """
    values = []
    excluded = 0
    for row in rows:
        value = row.get(header, "")
        number = (
            _decimal(value)
            if value != "" and type_is_valid(value, col_type)
            else None
        )
        if number is None:
            excluded += 1
        else:
            values.append(number)
    return _decimal_sum(values), excluded


def _excluded_note(excluded, column):
    if not excluded:
        return ""
    cells = "cell was" if excluded == 1 else "cells were"
    return (
        f"; {excluded} blank or invalid {column} {cells} "
        "excluded from the sum, so fix or confirm those cells "
        "first and the total may change"
    )


def _filtered_rows(rule, rows, columns, headers):
    """Rows a filtered rule counts, with delivery indexes.

    Returns (matched, filtered, skipped), matched as
    (index, row) pairs. Matching is exact string
    equality on the delivered cell, the same rule required-if
    triggers use. A well-formed cell that does not match is a
    chosen exclusion, counted as filtered and disclosed separately
    from skipped cells. A blank or type-invalid filter cell is
    broken data, not a choice, so it counts as skipped; its own
    required or type violation already flags it. Filtered rows
    are never examined further, so their other cells cannot also
    count as skipped.
    """
    filter_column = rule.get("filter_column")
    if filter_column is None:
        return list(enumerate(rows)), 0, 0
    wanted = set(rule.get("filter_values") or [])
    header = headers[filter_column]
    filter_type = columns[filter_column].get("type", "string")
    filter_format = columns[filter_column].get("date_format")
    matched, filtered, skipped = [], 0, 0
    for index, row in enumerate(rows):
        value = row.get(header, "")
        if value == "" or not type_is_valid(
            value, filter_type, filter_format
        ):
            skipped += 1
        elif value in wanted:
            # Keep the delivery index: a row-blaming rule must
            # name the row in the file, not its filtered position.
            matched.append((index, row))
        else:
            filtered += 1
    return matched, filtered, skipped


def _filter_note(rule, filtered, matched=None):
    if rule.get("filter_column") is None:
        return ""
    if matched == 0:
        return (
            "; no rows matched the filter, so nothing was "
            "counted; check the filter spelling (matching is "
            "exact, including capitalization) or whether this "
            "delivery should contain matching rows"
        )
    rows_word = "row" if filtered == 1 else "rows"
    return (
        f"; only rows matching the filter counted, "
        f"{filtered} {rows_word} did not match"
    )


def _group_rows(rows, header, group_column):
    """Rows bucketed by group value, plus ungroupable row count.

    A blank or type-invalid group cell cannot be attributed to a
    group, so the row is not judged by the group rule; its own
    required or type violation already flags it. Counted as
    skipped so the exclusion is disclosed, never silent.
    """
    groups = {}
    skipped = 0
    for row in rows:
        group = row.get(header, "")
        if group == "" or not type_is_valid(
            group,
            group_column.get("type", "string"),
            group_column.get("date_format"),
        ):
            skipped += 1
            continue
        groups.setdefault(group, []).append(row)
    return groups, skipped
