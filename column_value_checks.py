"""Single-column value checks for the validation engine.

Track MU split: ``_coerce_limit`` and ``value_satisfies_column``
live here so the engine module keeps only the validate core.
Patch this module (column_value_checks), not engine, when a moved
name needs a test double: engine re-exports both names, but the
leaf calls its own globals.
"""

import re

import redos
from primitives import _comparable, parse_date, type_is_valid  # noqa: F401

def _coerce_limit(limit, col_type: str, date_format=None):
    # Compare numeric limits as floats so an integer min of 0.5 stays 0.5;
    # date limits normalize to ISO strings (lexicographic order matches
    # date order), accepting the same formats as delivered values.
    if col_type in ("integer", "number"):
        return float(limit)
    if col_type == "date":
        parsed, _ambiguous = parse_date(str(limit), date_format)
        return parsed.isoformat() if parsed else str(limit)
    return str(limit)


def value_satisfies_column(column, value):
    """True when value passes the column rules other than allowed.

    Used before adding a value to an allowed list, so the contract
    never both allows and forbids the same value through its type,
    range, or pattern rules.
    """
    col_type = column.get("type", "string")
    date_format = column.get("date_format")
    if not type_is_valid(value, col_type, date_format):
        return False
    if col_type in ("integer", "number", "date"):
        comparable = _comparable(value, col_type, date_format)
        minv, maxv = column.get("min"), column.get("max")
        if minv is not None and comparable < _coerce_limit(
            minv, col_type, date_format
        ):
            return False
        if maxv is not None and comparable > _coerce_limit(
            maxv, col_type, date_format
        ):
            return False
    pattern = column.get("pattern")
    if pattern:
        try:
            compiled = redos.compile_pattern(pattern)
            if not redos.safe_fullmatch(compiled, value):
                return False
        except (re.error, redos.PatternUnsafeError, redos.PatternTimeoutError):
            return False
    return True
