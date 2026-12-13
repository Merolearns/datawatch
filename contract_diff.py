"""Plain-language diff between two contract versions.

Compares column rules only: columns added or removed, and per-column
rule changes (type, required, unique, min, max, pattern, allowed
values, header aliases, date format, severity). No cell data is
involved; contracts never
contain any.
"""

_RULE_LABELS = (
    ("type", "Type"),
    ("required", "Required"),
    ("unique", "Unique"),
    ("min", "Minimum"),
    ("max", "Maximum"),
    ("pattern", "Pattern"),
    ("allowed", "Allowed values"),
    ("aliases", "Header aliases"),
    ("date_format", "Date format"),
    ("severity", "Severity"),
)


def _columns(contract):
    columns = {}
    for column in (contract or {}).get("columns") or []:
        if isinstance(column, dict) and isinstance(column.get("name"), str):
            columns[column["name"]] = column
    return columns


def _rule_value(column, key):
    if key == "type":
        return column.get("type") or "string"
    if key in ("required", "unique"):
        return bool(column.get(key))
    if key == "severity":
        return column.get("severity") or "error"
    if key in ("allowed", "aliases"):
        values = column.get(key)
        return list(values) if values else None
    value = column.get(key)
    return value if value not in (None, "") else None


def _show(value):
    if value is None:
        return "not set"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "not set"
    return str(value)


def contract_diff(previous, current):
    """Diff of current against previous.

    Returns {"added": [names], "removed": [names],
    "changed": [{"column": name, "changes": ["Type: string to integer",
    ...]}]}. A column rename reads as one removal plus one addition,
    which is exactly how validation treats it.
    """
    before = _columns(previous)
    after = _columns(current)
    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    changed = []
    for name, column in after.items():
        if name not in before:
            continue
        changes = []
        for key, label in _RULE_LABELS:
            old = _rule_value(before[name], key)
            new = _rule_value(column, key)
            if old != new:
                changes.append(f"{label}: {_show(old)} to {_show(new)}")
        if changes:
            changed.append({"column": name, "changes": changes})
    return {"added": added, "removed": removed, "changed": changed}
