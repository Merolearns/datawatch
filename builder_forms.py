"""Dataset builder form helpers (track FA).

Extracted verbatim from builder_routes.py: contract form
parsing. Expected-list form helpers live in
builder_list_forms.py (track KN), cross-rule form parsing in
builder_cross_forms.py, and the builder prefill row builder
in builder_prefill.py (track NW); all are re-exported below.
Leaf module: imports only math
and engine, never builder_routes or app. builder_routes
re-exports every name below identically, so existing callers
(including the app.py re-exports for the trust route) are
unchanged. Pinned by tests/test_builder_split_fa.py.
"""

import math

import engine
from builder_cross_forms import (  # noqa: F401  (re-exported)
    _builder_rule_prefill,
    _parse_cross_rules_form,
    _rule_rows,
)
from builder_list_forms import (  # noqa: F401  (re-exported)
    _builder_list_prefill,
    _list_rows,
    _parse_expected_lists_form,
)
from builder_prefill import _builder_prefill  # noqa: F401  (re-exported)


def _col(name, col_type, required=False, unique=False, min=None, max=None,
         pattern=None, allowed=None):
    return {
        "name": name,
        "type": col_type,
        "required": required,
        "unique": unique,
        "min": min,
        "max": max,
        "pattern": pattern,
        "allowed": allowed,
    }


ORDERS_CONTRACT = {
    "name": "orders",
    "columns": [
        _col("order_id", "integer", required=True, unique=True),
        _col("customer_email", "email", required=True),
        _col("amount", "number", required=True, min=0),
        _col("status", "string", required=True,
             allowed=["pending", "paid", "shipped", "refunded"]),
        _col("created_at", "date", required=True),
    ],
}


def _to_limit(raw, col_type):
    """Parse a min/max form value: float for numeric columns, ISO string for
    dates, None when blank. Returns (value, error-or-None)."""
    if len(raw or "") > engine.MAX_LIMIT:
        return None, f"Min/max can have up to {engine.MAX_LIMIT} characters."
    raw = (raw or "").strip()
    if not raw:
        return None, None
    if col_type in ("integer", "number"):
        try:
            number = float(raw)
            if not math.isfinite(number):
                return None, "Min/max must be a finite number."
            return number, None
        except ValueError:
            return None, f"Min/max must be a number, got {raw!r}."
    return raw, None


def _parse_contract_form(form):
    """Build a contract dict from the builder form.

    Returns (contract, error): error is a plain string when the form is
    invalid (duplicate column, bad number, bad regex), else None.
    """
    names = form.getlist("col_name")
    types = form.getlist("col_type")
    requireds = form.getlist("col_required")
    uniques = form.getlist("col_unique")
    mins = form.getlist("col_min")
    maxs = form.getlist("col_max")
    patterns = form.getlist("col_pattern")
    alloweds = form.getlist("col_allowed")
    aliases_list = form.getlist("col_aliases")
    date_formats = form.getlist("col_date_format")
    severities = form.getlist("col_severity")
    rule_severities = {
        kind: form.getlist(f"col_severity_{kind}")
        for kind in engine.SEVERITY_RULES
    }

    if len(names) > engine.MAX_COLUMNS:
        return None, f"A contract can have up to {engine.MAX_COLUMNS} columns."
    columns = []
    seen_names = set()
    for i in range(len(names)):
        name = names[i].strip()
        if not name:
            continue
        if len(name) > engine.MAX_COLUMN_NAME:
            return None, f"Column names can have up to {engine.MAX_COLUMN_NAME} characters."
        if name in seen_names:
            return None, f"Column {name!r} is listed twice."
        seen_names.add(name)

        col_type = types[i].strip() if i < len(types) else "string"
        min_raw = mins[i] if i < len(mins) else ""
        max_raw = maxs[i] if i < len(maxs) else ""
        minv, err = _to_limit(min_raw, col_type)
        if err:
            return None, f"{name}: {err}"
        maxv, err = _to_limit(max_raw, col_type)
        if err:
            return None, f"{name}: {err}"
        pattern = (
            patterns[i].strip() if i < len(patterns) and patterns[i].strip() else None
        )
        col = {
            "name": name,
            "type": col_type,
            "required": (requireds[i] == "yes") if i < len(requireds) else False,
            "unique": (uniques[i] == "yes") if i < len(uniques) else False,
            "min": minv,
            "max": maxv,
            "pattern": pattern,
            "allowed": None,
            "aliases": None,
        }
        if (
            i < len(date_formats)
            and col_type == "date"
            and date_formats[i].strip() in engine.DATE_FORMATS
        ):
            col["date_format"] = date_formats[i].strip()
        # Severity is stored only when it is not the error default, so
        # existing contracts keep their exact shape.
        if i < len(severities) and severities[i].strip() == "warning":
            col["severity"] = "warning"
        # Per-rule overrides: blank means follow the column severity.
        # The map is stored only when at least one override is set.
        overrides = {}
        for kind in engine.SEVERITY_RULES:
            values = rule_severities[kind]
            value = values[i].strip() if i < len(values) else ""
            if not value:
                continue
            if value not in engine.SEVERITIES:
                return None, (
                    f"{name}: {kind} severity must be error, warning, "
                    "or blank for the column severity."
                )
            if value != col.get("severity", "error"):
                overrides[kind] = value
        if overrides:
            col["severity_rules"] = overrides

        if i < len(aliases_list):
            raw_aliases = aliases_list[i]
            if len(raw_aliases) > engine.MAX_ALIASES * (
                engine.MAX_COLUMN_NAME + 1
            ):
                return None, f"Header aliases for {name!r} exceed the text limit."
            aliases = []
            for alias in raw_aliases.split(","):
                alias = alias.strip()
                if alias and alias not in aliases:
                    aliases.append(alias)
            if aliases:
                col["aliases"] = aliases

        if i < len(alloweds):
            raw_allowed = alloweds[i]
            if len(raw_allowed) > engine.MAX_ALLOWED * (engine.MAX_ALLOWED_VALUE + 1):
                return None, f"Allowed values for {name!r} exceed the text limit."
            allowed = [x.strip() for x in raw_allowed.split(",") if x.strip()]
            if allowed:
                col["allowed"] = allowed

        columns.append(col)

    contract = {
        "name": form.get("dataset_name", "").strip() or "Untitled dataset",
        "columns": columns,
    }
    rules, error = _parse_cross_rules_form(form)
    if error:
        return None, error
    if rules:
        contract["cross_rules"] = rules
    lists, error = _parse_expected_lists_form(form)
    if error:
        return None, error
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=contract["name"], check_patterns=True)
    except ValueError as exc:
        return None, str(exc)
    return contract, None


CONTRACT_EXPORT_FORMAT = "datawatch-contract"
CONTRACT_IMPORT_MAX_BYTES = 1024 * 1024
_CONTRACT_COLUMN_KEYS = (
    "name", "type", "required", "unique", "min", "max", "pattern", "allowed",
    "aliases", "date_format", "severity", "severity_rules",
)


def _keep_contract_key(column, key):
    """Export/import shape: omit unset date_format, default severity,
    and empty per-rule overrides so older contracts stay identical."""
    if key == "date_format":
        return column.get(key) is not None
    if key == "severity":
        return column.get(key) == "warning"
    if key == "severity_rules":
        return bool(column.get(key))
    return True
