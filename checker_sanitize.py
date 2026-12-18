"""Contract sanitizing for the free checker (track IG).

Moved verbatim from checker.py: rebuilding a contract from
untrusted input using whitelisted keys only, plus the compact
form stored for the save-as-recurring flow. Patch
checker_sanitize, not checker, for these names: checker
re-exports them identically, but leaf-internal calls resolve
here.
"""

import datetime
import math

import engine
import examples as _examples
from checker_parsing import MAX_COLUMNS
from checker_templates import TEMPLATES

TYPES = ("string", "integer", "number", "boolean", "date", "email")

EXAMPLES = _examples.EXAMPLES

TEMPLATE_PATTERNS = {
    c["pattern"]
    for t in (*TEMPLATES.values(), *EXAMPLES.values())
    for c in t["columns"]
    if c["pattern"]
}


def _compact(contract):
    # Keep only set keys so the save form's hidden field stays small.
    # Identity checks, not `in`: a minimum of 0 is a real rule and
    # 0 == False would silently drop it.
    compact = {
        "name": contract["name"],
        "columns": [
            {k: v for k, v in c.items() if v is not None and v is not False}
            for c in contract["columns"]
        ],
    }
    if contract.get("cross_rules"):
        compact["cross_rules"] = [dict(r) for r in contract["cross_rules"]]
    if contract.get("expected_lists"):
        compact["expected_lists"] = {
            name: list(values)
            for name, values in contract["expected_lists"].items()
        }
    return compact


def _limit(value, col_type):
    """A whitelisted min/max: a finite number, or an ISO date string
    for a date column. Anything else becomes no limit."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    if col_type == "date" and isinstance(value, str):
        try:
            datetime.datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None
        return value
    return None


_CROSS_RULE_KEYS = {
    "date_order": ("kind", "left", "right", "severity"),
    "compare": ("kind", "left", "op", "right", "tolerance", "severity"),
    "product": (
        "kind", "left", "right", "result",
        "tolerance", "relative_tolerance", "severity",
    ),
    "required_if": (
        "kind", "when_column", "when_value", "column", "severity",
    ),
    "sum_equals": (
        "kind", "column", "expected", "expected_column", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "balance": (
        "kind", "left", "right", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "total_band": (
        "kind", "column", "min", "max",
        "filter_column", "filter_values", "severity",
    ),
    "row_count_band": ("kind", "min_rows", "max_rows", "severity"),
    "group_unique": (
        "kind", "column", "group_by",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_sum_equals": (
        "kind", "column", "group_by", "expected", "expected_column",
        "tolerance", "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_count_band": (
        "kind", "group_by", "min_rows", "max_rows",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
}


def cross_rule_keys(kind):
    """Whitelisted keys for a cross-rule kind, or None if unknown."""
    return _CROSS_RULE_KEYS.get(kind)


def sanitize_expected_lists(raw):
    """Whitelisted named expected lists from untrusted input.

    Keeps only well-shaped name-to-values entries within the
    contract caps; anything else is dropped, and a rule that
    referenced a dropped list is dropped whole by
    sanitize_cross_rules rather than silently weakened.
    """
    if not isinstance(raw, dict):
        return {}
    lists = {}
    for name, values in list(raw.items())[:engine.MAX_EXPECTED_LISTS]:
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= engine.MAX_EXPECTED_LIST_NAME
            or name != name.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
            or engine.group_values_problem(values)
        ):
            continue
        lists[name] = list(values)
    return lists


def sanitize_cross_rules(raw_rules, column_names, list_names=None):
    """Whitelisted cross-field rules referencing kept columns only.

    Rules with an unknown kind, unknown columns, or nonsense values
    are dropped, matching how untrusted columns are handled; the
    surviving rules still go through engine.validate_contract with
    the rest of the contract. A grouped rule referencing a named
    expected list survives only when that list survived too
    (list_names); dropping just the reference would silently
    weaken the rule, so the rule drops whole.
    """
    if not isinstance(raw_rules, list):
        return []
    rules = []
    for raw in raw_rules[:engine.MAX_CROSS_RULES]:
        if not isinstance(raw, dict):
            continue
        keys = _CROSS_RULE_KEYS.get(raw.get("kind"))
        if keys is None:
            continue
        if (
            ("expected_groups" in raw or "expected_list" in raw
             or "strict_groups" in raw)
            and "expected_groups" not in keys
        ) or (
            raw.get("strict_groups") is True
            and not raw.get("expected_groups")
            and not raw.get("expected_list")
        ) or (
            raw.get("expected_groups") and raw.get("expected_list")
        ) or (
            raw.get("expected_list")
            and raw.get("expected_list") not in (list_names or set())
        ):
            # Stripping expected/strict data would silently
            # weaken the rule; drop it whole instead.
            continue
        rule = {
            key: raw.get(key)
            for key in keys
            if raw.get(key) is not None
            and (key != "severity" or raw.get(key) == "warning")
            and (key != "strict_groups" or raw.get(key) is True)
        }
        if any(
            name not in column_names
            for name in engine.cross_rule_columns(rule)
        ):
            continue
        rules.append(rule)
    return rules


def sanitize_contract(raw):
    """Rebuild a contract from untrusted input using whitelisted keys only."""
    if not isinstance(raw, dict) or not isinstance(raw.get("columns"), list):
        return None
    columns, seen = [], set()
    for c in raw["columns"][:MAX_COLUMNS]:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name", "")).strip()[:100]
        if not name or name in seen:
            continue
        seen.add(name)
        allowed = c.get("allowed")
        col_type = c.get("type") if c.get("type") in TYPES else "string"
        columns.append(
            {
                "name": name,
                "type": col_type,
                "required": c.get("required") is True,
                "unique": c.get("unique") is True,
                "min": _limit(c.get("min"), col_type),
                "max": _limit(c.get("max"), col_type),
                "pattern": c.get("pattern")
                if c.get("pattern") in TEMPLATE_PATTERNS
                else None,
                "allowed": [str(a)[:200] for a in allowed[:100]]
                if isinstance(allowed, list) and allowed
                else None,
            }
        )
    for column, raw_column in zip(columns, raw["columns"]):
        if (
            isinstance(raw_column, dict)
            and raw_column.get("date_format") in engine.DATE_FORMATS
            and column["type"] == "date"
        ):
            column["date_format"] = raw_column["date_format"]
        if isinstance(raw_column, dict) and raw_column.get("severity") == "warning":
            column["severity"] = "warning"
        if isinstance(raw_column, dict) and "severity_rules" in raw_column:
            raw_overrides = raw_column["severity_rules"]
            if not isinstance(raw_overrides, dict) or any(
                kind not in engine.SEVERITY_RULES
                or value not in engine.SEVERITIES
                for kind, value in raw_overrides.items()
            ):
                # Never silently drop an override: dropping an error
                # override on a warning column would downgrade a
                # failing rule to a warning without anyone choosing it.
                return None
            overrides = {
                kind: value
                for kind, value in raw_overrides.items()
                if value != column.get("severity", "error")
            }
            if overrides:
                column["severity_rules"] = overrides
    if not columns:
        return None
    for column in columns:
        low, high = column["min"], column["max"]
        if low is not None and high is not None and low > high:
            return None
    contract = {
        "name": str(raw.get("name") or "").strip()[:engine.MAX_NAME] or "Checked file",
        "columns": columns,
    }
    lists = sanitize_expected_lists(raw.get("expected_lists"))
    if raw.get("expected_lists") is not None and (
        lists != raw.get("expected_lists")
    ):
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect; refuse
        # the contract instead of dropping protection quietly.
        return None
    raw_rules = raw.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and (
            (
                rule.get("expected_list")
                and rule.get("expected_list") not in lists
            )
            or (
                rule.get("expected_groups")
                and rule.get("expected_list")
            )
        )
        for rule in raw_rules
    ):
        return None
    rules = sanitize_cross_rules(raw_rules, seen, set(lists))
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=contract["name"], check_patterns=True)
    except ValueError:
        return None
    return contract
