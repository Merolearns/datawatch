"""Contract shape limits and column severity helpers (track TL).

Extracted verbatim from contract_validation.py: the contract
shape limit constants, the per-column rule severity lookup, and
the value shortener. contract_validation imports every name here
back, so engine and every other existing caller is unchanged.
contract_shape is canonical for patching the moved names at their
definition. contract_validation holds its own import bindings, so
patching a name on contract_validation still governs
validate_contract exactly as before, while patching the name here
does not reach the binding contract_validation already holds.
"""

from cross_rules import SEVERITIES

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
