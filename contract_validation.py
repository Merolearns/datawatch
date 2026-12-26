"""Contract validation and semantic comparison (track GI).

Extracted verbatim from engine.py: contract shape limits, column
rule severity, contract validation, and the semantic equality check
behind the no-op save guard. engine re-exports every name here so
existing callers are unchanged. contract_validation is canonical
for patching validate_contract; MAX_VIOLATIONS and
WARNING_SCORE_WEIGHT stayed in engine with the scoring code.
Track PE moved the semantic comparison pair itself into
contract_semantics.py; both names are re-exported below, and
contract_semantics is canonical for patching them.
Track TL moved the shape limit constants, the column rule
severity lookup, and the value shortener into contract_shape.py;
all are re-exported below, and contract_shape is canonical for
patching them at their definition.
"""

import math

import redos
from cross_rules import (
    MAX_ALLOWED_VALUE,
    SEVERITIES,
    _validate_cross_rules,
    _validate_expected_lists,
)

# Track PE split: semantic comparison lives in
# contract_semantics.py; re-exported here so every existing
# caller is unchanged.
from contract_semantics import (  # noqa: F401
    _semantic_column,
    contracts_semantically_equal,
)

# Track TL split: shape limits and column helpers live in
# contract_shape.py; re-exported here so every existing caller
# is unchanged.
from contract_shape import (  # noqa: F401
    DATE_FORMATS,
    MAX_ALIASES,
    MAX_ALIAS_TEXT,
    MAX_ALLOWED,
    MAX_ALLOWED_TEXT,
    MAX_COLUMN_NAME,
    MAX_COLUMNS,
    MAX_FILENAME,
    MAX_LIMIT,
    MAX_NAME,
    SEVERITY_RULES,
    TYPES,
    column_rule_severity,
    shorten,
)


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
