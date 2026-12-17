"""Generic validation primitives (track EU).

Extracted verbatim from cross_rules.py: date parsing, type
checks, violation records, exact-decimal helpers, and semantic
number canonicalization. engine and cross_rules re-export every
name here so existing callers are unchanged. This leaf imports
only the standard library, so no module cycle can form through
it.
"""

import datetime
import math
import re
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, localcontext

def _semantic_number(value):
    """Canonical form for a numeric contract value, so 0, 0.0, and
    "0" compare equal. Non-numeric values pass through unchanged."""
    if isinstance(value, bool) or value is None:
        return value
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return value
    if not number.is_finite():
        return value
    if number == 0:
        number = Decimal(0)
    return ("number", format(number.normalize(), "f"))


def _show_rule_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    return format(value, ".15g")


_ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")


_SLASH_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def parse_date(value, date_format=None):
    """Parse a delivered date. Returns (date or None, ambiguous).

    Accepted: ISO YYYY-MM-DD always; slash dates MM/DD/YYYY or
    DD/MM/YYYY when the contract declares mdy or dmy, or when one
    part is over 12 so the order is provable. An undeclared slash
    date with both parts at most 12 is ambiguous: it returns
    (None, True) so validation flags it instead of guessing which
    client convention sent it. A declared iso format accepts ISO
    only.
    """
    if not isinstance(value, str):
        return None, False
    match = _ISO_DATE.fullmatch(value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return datetime.date(year, month, day), False
        except ValueError:
            return None, False
    match = _SLASH_DATE.fullmatch(value)
    if not match or date_format == "iso":
        return None, False
    first, second, year = (int(part) for part in match.groups())
    if date_format == "mdy":
        month, day = first, second
    elif date_format == "dmy":
        day, month = first, second
    elif first > 12 and second <= 12:
        day, month = first, second
    elif second > 12 and first <= 12:
        month, day = first, second
    elif first <= 12 and second <= 12:
        return None, True
    else:
        return None, False
    try:
        return datetime.date(year, month, day), False
    except ValueError:
        return None, False


def type_is_valid(value: str, col_type: str, date_format=None) -> bool:
    if col_type == "string":
        return True
    if col_type == "integer":
        return bool(re.fullmatch(r"-?\d+", value))
    if col_type == "number":
        try:
            return math.isfinite(float(value))
        except ValueError:
            return False
    if col_type == "boolean":
        return value.lower() in {"true", "false", "1", "0", "yes", "no"}
    if col_type == "date":
        return parse_date(value, date_format)[0] is not None
    if col_type == "email":
        return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))
    return True


def _comparable(value: str, col_type: str, date_format=None):
    if col_type == "integer":
        return int(value) if len(value) <= 100 else Decimal(value)
    if col_type == "number":
        return float(value)
    if col_type == "date":
        parsed, _ambiguous = parse_date(value, date_format)
        return parsed.isoformat() if parsed else value
    return value


def _violation(
    row, column, rule, message, value, severity="error",
    group=None, group_by=None, deviation=None, expected=None,
):
    violation = {
        "row": row,
        "column": column,
        "rule": rule,
        "severity": severity,
        "message": message,
        "value": value,
    }
    if group is not None:
        # Grouped-rule violations name their group so the owner
        # can acknowledge one group's warnings without covering
        # every group the rule judges.
        violation["group"] = group
        violation["group_by"] = group_by
    if deviation is not None:
        # Numeric aggregate failures carry how far the delivered
        # total sits from what the rule expects, signed (negative
        # is short, positive is over), as an exact decimal
        # string, so a deviation-bound acknowledgement can tell
        # a cent from a fortune and a shortfall from a surplus.
        # Failures with no
        # numeric distance (a blank or disagreeing total column,
        # a missing group) carry none.
        violation["deviation"] = _show_decimal(deviation)
    if expected is not None:
        # The expected total the deviation is measured from, so a
        # materiality acknowledgement bound (a percentage of
        # expected) can judge the same failure at any scale.
        violation["expected"] = _show_decimal(expected)
    return violation


def _decimal(value):
    """Exact decimal for a type-valid numeric cell, or None.

    Decimal arithmetic keeps money products exact (3 x 0.10 is 0.30,
    not a float approximation), so tolerance means what it says.
    """
    try:
        number = Decimal(value)
    except (ValueError, ArithmeticError):
        return None
    return number if number.is_finite() else None


@contextmanager
def _exact_decimal(*numbers):
    """Decimal arithmetic at full operand precision.

    The default context rounds at 28 significant digits, which would
    make a product of large integers quietly inexact. Precision here
    covers every digit the operands carry (cell caps bound the size).
    """
    digits = sum(len(number.as_tuple().digits) for number in numbers)
    with localcontext() as context:
        context.prec = max(50, digits + 10)
        yield


def _show_decimal(number):
    if not number:
        return "0"
    # normalize() rounds to the context precision (28 by default),
    # which would quietly rewrite a large exact sum; give it room
    # for every digit the number carries.
    with localcontext() as context:
        context.prec = max(50, len(number.as_tuple().digits) + 10)
        return format(number.normalize(), "f")


def _decimal_sum(values):
    """Exact sum of Decimals at full operand precision."""
    if not values:
        return Decimal(0)
    high = max(value.adjusted() for value in values)
    low = min(value.as_tuple().exponent for value in values)
    precision = max(50, high - low + len(str(len(values))) + 2)
    with localcontext() as context:
        context.prec = precision
        return sum(values, Decimal(0))
