"""Per-column profiling for a validated CSV run.

Pure functions, stdlib only. Never raises on weird values — anything that
cannot be parsed is skipped (the validator already flags it).
"""

import datetime
import math
from collections import Counter

import engine


def _parse_number(value, col_type):
    try:
        number = int(value) if col_type == "integer" else float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_date(value):
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return round(float(ordered[mid]), 2)
    return round(ordered[mid - 1] / 2 + ordered[mid] / 2, 2)


def profile_columns(rows, contract):
    """Return {column_name: stats} for each column in the contract."""
    contract = contract or {}
    engine.validate_contract(contract)
    header = [key for key in rows[0] if key is not None] if rows else []
    resolved, _conflicts = engine.resolve_columns(header, contract)
    engine.validate_rows(
        rows, contract, present=sum(1 for arrived in resolved.values() if arrived)
    )
    result = {}
    columns = contract.get("columns", []) if contract else []

    for col in columns:
        name = col.get("name")
        if not name:
            continue
        col_type = col.get("type", "string")

        # A column that never appears in the data (under its name or an
        # alias) gets a marker and nothing else.
        arrived = resolved.get(name)
        if rows and arrived is None:
            result[name] = {"missing": True}
            continue

        total = len(rows)
        nulls = 0
        values = []
        for row in rows:
            value = row.get(arrived or name, "")
            if value == "":
                nulls += 1
            else:
                values.append(value)

        stats = {
            "rows": total,
            "nulls": nulls,
            "null_pct": round(100 * nulls / total, 1) if total else 0.0,
        }

        if col_type in ("integer", "number"):
            stats["distinct"] = len(set(values))
            numbers = [
                n for n in (_parse_number(v, col_type) for v in values) if n is not None
            ]
            if numbers:
                stats["min"] = min(numbers)
                stats["max"] = max(numbers)
                scale = max(abs(stats["min"]), abs(stats["max"])) or 1
                stats["mean"] = round(math.fsum(n / scale for n in numbers) / len(numbers) * scale, 2)
                stats["median"] = _median(numbers)
            else:
                stats["min"] = None
                stats["max"] = None
                stats["mean"] = None
                stats["median"] = None
        elif col_type == "date":
            stats["distinct"] = len(set(values))
            dates = [d for d in (_parse_date(v) for v in values) if d is not None]
            if dates:
                stats["earliest"] = min(dates).isoformat()
                stats["latest"] = max(dates).isoformat()
            else:
                stats["earliest"] = None
                stats["latest"] = None
        else:
            counts = Counter(values)
            stats["distinct"] = len(counts)
            stats["top_values"] = [
                {"value": engine.shorten(value), "count": count}
                for value, count in counts.most_common(5)
            ]

        result[name] = stats

    return result
