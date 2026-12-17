"""Contract validation and semantic comparison (track GI).

Extracted verbatim from engine.py: contract shape limits, column
rule severity, contract validation, and the semantic equality check
behind the no-op save guard. engine re-exports every name here so
existing callers are unchanged. contract_validation is canonical
for patching the moved names; MAX_VIOLATIONS and
WARNING_SCORE_WEIGHT stayed in engine with the scoring code.
"""

import math

import redos
from cross_rules import (
    MAX_ALLOWED_VALUE,
    SEVERITIES,
    _semantic_cross_rule,
    _validate_cross_rules,
    _validate_expected_lists,
)
from primitives import _semantic_number

TYPES = frozenset(("string", "integer", "number", "boolean", "date", "email"))
MAX_COLUMNS = 100
MAX_NAME = 120
MAX_COLUMN_NAME = 100
MAX_ALLOWED = 100
MAX_ALLOWED_TEXT = 100_000
# Header aliases: alternate names a client may send for one contract
# column (Email Address becomes email). Matching is exact and
# case-sensitive, like contract column names themselves; headers are
# stripped of surrounding whitespace at parse time on every path.
MAX_ALIASES = 5
MAX_ALIAS_TEXT = 10_000
MAX_LIMIT = 100
MAX_FILENAME = 255
# Contract-declared date order for slash dates. Undeclared slash dates
# are accepted only when one part is over 12, so the order is provable;
# an ambiguous value such as 03/04/2026 is flagged, never guessed.
DATE_FORMATS = frozenset(("iso", "mdy", "dmy"))
# Per-rule severity overrides live under a column's "severity_rules"
# map, omitted when empty so existing contracts keep their exact
# shape. Keys name the rule kinds a column check can break; "missing"
# is the missing-column check (violation rule "missing_column").
# Alias conflicts are structural and always errors, so they have no
# override. Cross-field rules carry their own "severity", stored
# only when warning.
SEVERITY_RULES = (
    "required", "type", "range", "pattern", "allowed", "unique", "missing",
)



def column_rule_severity(column, rule):
    """Effective severity of one column rule: the per-rule override
    when set, else the column severity, else error."""
    overrides = column.get("severity_rules")
    if isinstance(overrides, dict):
        override = overrides.get(rule)
        if override in SEVERITIES:
            return override
    severity = column.get("severity")
    return severity if severity in SEVERITIES else "error"


def shorten(value, limit=1000):
    marker = " [truncated]"
    if value is not None and len(value) > limit:
        return value[:limit - len(marker)] + marker
    return value


def validate_contract(contract, *, name=None, check_patterns=False):
    if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= MAX_NAME):
        raise ValueError(f"Dataset name must be 1 to {MAX_NAME} characters.")
    columns = contract.get("columns", [])
    if not isinstance(columns, list) or len(columns) > MAX_COLUMNS:
        raise ValueError(f"A contract can have up to {MAX_COLUMNS} columns.")
    seen = set()
    claimed = {}  # header name -> contract column that claims it
    allowed_text = 0
    alias_text = 0
    for column in columns:
        if not isinstance(column, dict):
            raise ValueError("Invalid contract column.")
        label = column.get("name")
        if not isinstance(label, str) or not 1 <= len(label) <= MAX_COLUMN_NAME:
            raise ValueError(f"Column names must be 1 to {MAX_COLUMN_NAME} characters.")
        if label in seen:
            raise ValueError(f"Column {label!r} is listed twice.")
        seen.add(label)
        if label in claimed:
            raise ValueError(
                f"Column {label!r} is already an alias of "
                f"{claimed[label]!r}; one header cannot feed two columns."
            )
        claimed[label] = label
        aliases = column.get("aliases")
        if aliases is not None:
            if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES:
                raise ValueError(
                    f"A column can have up to {MAX_ALIASES} header aliases."
                )
            for alias in aliases:
                if (
                    not isinstance(alias, str)
                    or not 1 <= len(alias) <= MAX_COLUMN_NAME
                    or alias != alias.strip()
                ):
                    raise ValueError(
                        f"Header aliases must be 1 to {MAX_COLUMN_NAME} "
                        "characters with no surrounding whitespace."
                    )
                alias_text += len(alias)
                if alias_text > MAX_ALIAS_TEXT:
                    raise ValueError(
                        f"Header aliases can have up to "
                        f"{MAX_ALIAS_TEXT:,} characters per contract."
                    )
                if alias == label:
                    raise ValueError(
                        f"Alias {alias!r} repeats the column name."
                    )
                if alias in claimed:
                    raise ValueError(
                        f"Alias {alias!r} for {label!r} is already "
                        f"claimed by {claimed[alias]!r}; one header "
                        "cannot feed two columns."
                    )
                claimed[alias] = label
        kind = column.get("type", "string")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError(f"Invalid column type for {label!r}.")
        date_format = column.get("date_format")
        if date_format is not None:
            if date_format not in DATE_FORMATS:
                raise ValueError(
                    f"Invalid date format for {label!r}; use iso, mdy, or dmy."
                )
            if kind != "date":
                raise ValueError(
                    f"Date format for {label!r} needs a date column."
                )
        severity = column.get("severity")
        if severity is not None and severity not in SEVERITIES:
            raise ValueError(
                f"Invalid severity for {label!r}; use error or warning."
            )
        severity_rules = column.get("severity_rules")
        if severity_rules is not None:
            if not isinstance(severity_rules, dict):
                raise ValueError(
                    f"Per-rule severity for {label!r} must be a map "
                    "of rule kind to error or warning."
                )
            for rule_kind, rule_severity in severity_rules.items():
                if rule_kind not in SEVERITY_RULES:
                    raise ValueError(
                        f"Unknown rule kind {rule_kind!r} in per-rule "
                        f"severity for {label!r}; use one of "
                        f"{', '.join(SEVERITY_RULES)}."
                    )
                if rule_severity not in SEVERITIES:
                    raise ValueError(
                        f"Invalid {rule_kind} severity for {label!r}; "
                        "use error or warning."
                    )
        if any(type(column.get(key, False)) is not bool for key in ("required", "unique")):
            raise ValueError("Required and unique must be booleans.")
        allowed = column.get("allowed")
        if allowed is not None:
            if not isinstance(allowed, list) or len(allowed) > MAX_ALLOWED:
                raise ValueError(f"A column can have up to {MAX_ALLOWED} allowed values.")
            for value in allowed:
                if not isinstance(value, str) or len(value) > MAX_ALLOWED_VALUE:
                    raise ValueError(f"Allowed values can have up to {MAX_ALLOWED_VALUE} characters.")
                allowed_text += len(value)
            if allowed_text > MAX_ALLOWED_TEXT:
                raise ValueError(f"Allowed values can have up to {MAX_ALLOWED_TEXT:,} characters per contract.")
        for key in ("min", "max"):
            value = column.get(key)
            if value is None:
                continue
            if type(value) not in (int, float, str):
                raise ValueError("Invalid min/max value.")
            if isinstance(value, int) and value.bit_length() > 333:
                raise ValueError("Min/max value is too large.")
            if len(str(value)) > MAX_LIMIT:
                raise ValueError(f"Min/max values can have up to {MAX_LIMIT} characters.")
            if kind in ("integer", "number") or isinstance(value, (int, float)):
                try:
                    finite = math.isfinite(float(value))
                except (ValueError, OverflowError):
                    finite = False
                if not finite:
                    raise ValueError("Min/max must be a finite number.")
        pattern = column.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str) or len(pattern) > redos.MAX_PATTERN_LENGTH:
                raise ValueError(f"Patterns can have up to {redos.MAX_PATTERN_LENGTH} characters.")
            if pattern and check_patterns:
                try:
                    redos.validate_pattern(pattern)
                except redos.PatternUnsafeError as exc:
                    raise ValueError(f"Pattern for {label!r} is not allowed: {exc}") from exc
    _validate_expected_lists(contract)
    _validate_cross_rules(contract, columns)


def _semantic_column(column):
    """One column with explicit defaults dropped and unordered
    lists sorted, so two spellings of the same checks compare
    equal. Column order itself stays significant."""
    if not isinstance(column, dict):
        return column
    result = {}
    for key, value in column.items():
        if key == "type" and value == "string":
            continue
        if key in ("required", "unique") and value is False:
            continue
        if key in (
            "min", "max", "pattern", "allowed", "aliases",
            "date_format",
        ) and value is None:
            continue
        if key == "severity" and value == "error":
            continue
        if key == "allowed" and isinstance(value, list):
            value = sorted(set(value))
            if not value:
                continue
        if key == "aliases" and isinstance(value, list) and not value:
            continue
        if key in ("min", "max") and column.get("type") in (
            "integer", "number",
        ):
            value = _semantic_number(value)
        result[key] = value
    overrides = result.get("severity_rules")
    if isinstance(overrides, dict):
        base = column.get("severity")
        base = base if base in SEVERITIES else "error"
        overrides = {
            kind: severity
            for kind, severity in overrides.items()
            if severity != base
        }
        if overrides:
            result["severity_rules"] = overrides
        else:
            result.pop("severity_rules", None)
    return result


def contracts_semantically_equal(first, second):
    """True when two contracts check exactly the same things,
    even if spelled differently: allowed-list order, alias order,
    filter and expected-group order, and explicit-versus-omitted
    defaults do not count as changes. Used by the no-op save
    guard so a cosmetic edit creates no version and reactivates
    no warning acknowledgements."""
    def normalized(contract):
        if not isinstance(contract, dict):
            return contract
        result = {}
        for key, value in contract.items():
            if key == "columns":
                value = [
                    _semantic_column(column)
                    for column in (value or [])
                ]
            elif key == "cross_rules":
                value = [
                    _semantic_cross_rule(rule)
                    for rule in (value or [])
                ]
                if not value:
                    continue
            result[key] = value
        result.setdefault("columns", [])
        return result

    return normalized(first) == normalized(second)
