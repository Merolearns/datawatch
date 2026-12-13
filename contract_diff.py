"""Plain-language diff between two contract versions.

Compares columns added or removed, per-column rule changes (type,
required, unique, min, max, pattern, allowed values, header
aliases, date format, severity, per-rule severity overrides),
cross-field rules added or removed, and named expected lists added,
removed, or changed by value. No cell data is involved; contracts
never contain any.
"""

import json

import engine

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
    ("severity_rules", "Per-rule severity"),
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
    if key == "severity_rules":
        overrides = column.get("severity_rules")
        if not isinstance(overrides, dict) or not overrides:
            return None
        return ", ".join(
            f"{kind} {overrides[kind]}"
            for kind in engine.SEVERITY_RULES
            if kind in overrides
        ) or None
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
    ...]}], "cross_rules_added": [plain descriptions],
    "cross_rules_removed": [...]}. A column rename reads as one
    removal plus one addition, which is exactly how validation
    treats it. A changed cross-field rule reads as one removal plus
    one addition.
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
    def rule_set(contract):
        rules = {}
        for rule in (contract or {}).get("cross_rules") or []:
            if isinstance(rule, dict):
                marker = json.dumps(rule, sort_keys=True, default=str)
                rules[marker] = engine.describe_cross_rule(rule, contract)
        return rules

    before_rules = rule_set(previous)
    after_rules = rule_set(current)

    def expected_lists(contract):
        lists = (contract or {}).get("expected_lists")
        if not isinstance(lists, dict):
            return {}
        return {
            name: list(values)
            for name, values in lists.items()
            if isinstance(name, str) and isinstance(values, list)
        }

    before_lists = expected_lists(previous)
    after_lists = expected_lists(current)
    lists_changed = []
    for name in sorted(set(before_lists) | set(after_lists)):
        old_values = before_lists.get(name)
        new_values = after_lists.get(name)
        if old_values == new_values:
            continue
        if old_values is None:
            lists_changed.append(
                f"Expected list {name!r} added: "
                f"{', '.join(new_values)}"
            )
        elif new_values is None:
            lists_changed.append(
                f"Expected list {name!r} removed: "
                f"{', '.join(old_values)}"
            )
        else:
            gained = [v for v in new_values if v not in old_values]
            lost = [v for v in old_values if v not in new_values]
            parts = []
            if gained:
                parts.append(f"added {', '.join(gained)}")
            if lost:
                parts.append(f"removed {', '.join(lost)}")
            if not parts:
                parts.append("reordered")
            lists_changed.append(
                f"Expected list {name!r} changed: {'; '.join(parts)}"
            )
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "cross_rules_added": [
            after_rules[marker]
            for marker in after_rules
            if marker not in before_rules
        ],
        "cross_rules_removed": [
            before_rules[marker]
            for marker in before_rules
            if marker not in after_rules
        ],
        "expected_lists_changed": lists_changed,
    }
