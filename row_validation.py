"""Row validation gate and run diff (track GO).

Extracted verbatim from engine.py: the shared validation
admission gate, run-to-run diff, and delivery row limits.
engine re-exports every name here so existing callers are
unchanged. row_validation is canonical for patching
_validation_slots.
"""

import threading
from collections import Counter
from functools import wraps

import parser_caps
from cross_rules import _summary_groups


# Shared by authenticated runs and the checker. Never wait while holding a
# request or scheduler thread. Two admitted jobs fit the single worker budget.
_validation_slots = threading.BoundedSemaphore(2)


class ValidationBusy(ValueError):
    pass


def validation_job(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not _validation_slots.acquire(blocking=False):
            raise ValidationBusy("Validation is busy. Try again shortly.")
        try:
            return fn(*args, **kwargs)
        finally:
            _validation_slots.release()

    return wrapped




def run_diff(current, previous):
    """What changed versus the previous completed run of the same dataset.

    Computed from stored exact aggregates only (score, row count, exact
    violation totals and per-column/rule counts), never from the capped
    violation list, so truncation cannot skew it. Returns None when there
    is no previous run to compare against.
    """
    if not previous:
        return None
    now_groups = _summary_groups(current)
    before_groups = _summary_groups(previous)
    def type_entry(key, count):
        column, rule, severity = key
        return {
            "column": column,
            "rule": rule,
            "severity": severity,
            "count": count,
        }

    new_types = [
        type_entry(key, count)
        for key, count in now_groups.items()
        if key not in before_groups
    ]
    resolved_types = [
        type_entry(key, count)
        for key, count in before_groups.items()
        if key not in now_groups
    ]
    new_types.sort(key=lambda item: (-item["count"], item["column"] or "", item["rule"]))
    resolved_types.sort(
        key=lambda item: (-item["count"], item["column"] or "", item["rule"])
    )
    now_columns = Counter()
    for (column, _rule, _severity), count in now_groups.items():
        now_columns[column] += count
    before_columns = Counter()
    for (column, _rule, _severity), count in before_groups.items():
        before_columns[column] += count
    column_changes = [
        {
            "column": column,
            "before": before_columns.get(column, 0),
            "after": now_columns.get(column, 0),
            "delta": now_columns.get(column, 0) - before_columns.get(column, 0),
        }
        for column in set(now_columns) | set(before_columns)
    ]
    column_changes = [change for change in column_changes if change["delta"]]
    column_changes.sort(
        key=lambda change: (-abs(change["delta"]), change["column"] or "")
    )
    return {
        "previous_run_id": previous.get("id"),
        "previous_created_at": previous.get("created_at"),
        "score_delta": round(current["score"] - previous["score"], 1),
        "total_rows_delta": current["total_rows"] - previous["total_rows"],
        "violations_total_delta": (
            current["violations_total"] - previous["violations_total"]
        ),
        "new_violation_types": new_types,
        "resolved_violation_types": resolved_types,
        "column_changes": column_changes[:5],
    }


def validate_rows(rows, contract, present=None):
    if present is None:
        present = sum(col["name"] in rows[0] for col in contract.get("columns", [])) if rows else 0
    if len(rows) > parser_caps.MAX_ROWS or len(rows) * present > parser_caps.MAX_CELLS:
        raise ValueError(f"Data exceeds the {parser_caps.MAX_ROWS:,} row or {parser_caps.MAX_CELLS:,} checked cell limit.")
    cells = chars = 0
    for row in rows:
        if len(row) > parser_caps.MAX_HEADER + 1:
            raise ValueError(f"Data can have up to {parser_caps.MAX_HEADER} columns.")
        cells += len(row)
        for key, value in row.items():
            values = value if key is None and isinstance(value, list) else (value,)
            if key is None:
                cells += len(values) - 1
            for item in values:
                if not isinstance(item, str) or len(item) > parser_caps.MAX_CELL:
                    raise ValueError(f"A data cell must be text up to {parser_caps.MAX_CELL:,} characters.")
                chars += len(item)
        if cells > parser_caps.MAX_CELLS or chars > parser_caps.MAX_TEXT:
            raise ValueError("Data exceeds the cell count or cell text limit.")
