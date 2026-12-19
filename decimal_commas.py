"""Decimal-comma number handling for semicolon-delimited files.

Extracted verbatim from parsers.py (track LE). parsers re-exports
every name here, and engine re-exports them from parsers, so existing
callers are unchanged. This leaf is the patch target for the moved
names: rebinding them on parsers or engine does not affect calls
made inside this module.
"""

import re


# European decimal-comma numbers in semicolon files: 1234,56 and
# 1.234.567,89 (dots group thousands). Plain integers and dot-decimal
# values are left alone, and comma files never get this treatment:
# there a comma is the delimiter, so guessing would corrupt data.
_DECIMAL_COMMA = re.compile(r"^-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d+$")


_PLAIN_NUMBER = re.compile(r"^-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")


def decimal_comma_columns(header, records):
    """Indexes of columns that are unambiguously numeric with decimal
    commas: every filled cell is number-shaped and at least one uses
    a decimal comma. Used when no contract declares column types, so
    a text column that merely contains a value like 1,50 among words
    is never rewritten."""
    indexes = []
    for index in range(len(header)):
        filled = [r[index].strip() for r in records if index < len(r) and r[index].strip()]
        if filled and any(_DECIMAL_COMMA.match(v) for v in filled) and all(
            _DECIMAL_COMMA.match(v) or _PLAIN_NUMBER.match(v) for v in filled
        ):
            indexes.append(index)
    return indexes


def normalize_decimal_commas(records, indexes=None):
    """Rewrite decimal-comma cells to decimal points in place.

    Only the given column indexes are touched (all columns when None,
    for direct callers that already scoped the records). Headers are
    never passed here. Returns how many cells changed, for
    source-info disclosure.
    """
    changed = 0
    for record in records:
        targets = range(len(record)) if indexes is None else indexes
        for index in targets:
            if index >= len(record):
                continue
            stripped = record[index].strip()
            if _DECIMAL_COMMA.match(stripped):
                record[index] = stripped.replace(".", "").replace(",", ".")
                changed += 1
    return changed
