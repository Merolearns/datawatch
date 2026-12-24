"""Flat JSON value conversion for delivery parsing.

Extracted verbatim from json_parsers.py (track OR). json_parsers
re-exports every name here so existing callers (and the parsers and
engine re-export chain) are unchanged. This leaf is the canonical
patch target for these names: json_parsers.parse_json_bytes resolves
them through its own module globals, so patching them on json_parsers
still intercepts the parse path, while direct callers of this leaf
should patch here. The leaf imports math only and never imports
json_parsers, parsers, or engine.
"""

import math


def _json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate key {key!r} in a JSON object.")
        obj[key] = value
    return obj


def _json_constant(name):
    raise ValueError(f"JSON value {name} is not allowed; use null for missing.")


def json_cell_text(value, row_no, column) -> str:
    """Flat JSON value to cell text. Nested objects/arrays are refused:
    a contract column is one value, and silently stringifying structure
    would hide a shape change in the delivery."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if value.bit_length() > 333:
            raise ValueError(
                f"Row {row_no} column {column!r} holds a number too large "
                "to check."
            )
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(
                f"Row {row_no} column {column!r} holds a non-finite number."
            )
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError(
                f"Row {row_no} column {column!r} contains a NUL character."
            )
        return value
    raise ValueError(
        f"Row {row_no} column {column!r} holds a nested "
        f"{'object' if isinstance(value, dict) else 'array'}; only flat "
        "values (text, number, boolean, null) can be checked."
    )
