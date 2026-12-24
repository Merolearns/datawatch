"""Semantic contract comparison (track PE).

Extracted verbatim from contract_validation.py: the per-column
normalizer and the semantic equality check behind the no-op save
guard. contract_validation re-exports both names, so engine and
every existing caller are unchanged. contract_semantics is
canonical for patching the moved names; resident callers in
contract_validation resolve them through contract_validation
globals, so patch contract_validation to intercept those.
"""

from cross_core import SEVERITIES, _semantic_cross_rule
from primitives import _semantic_number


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
