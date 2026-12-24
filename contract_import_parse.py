"""Contract import parsing (track OF).

Extracted verbatim from contract_io_routes.py with no behavior
change: the exported-contract JSON parser and the import name
sanitizer live here, binding the same column-key helpers from
builder_routes, and contract_io_routes re-exports both names
identically, so the dashboard_routes and app bindings are
unchanged. Patch target for the parsing helpers is this
module, contract_import_parse. The moved functions pickle
under this module path; old pickles resolve through the
re-export in contract_io_routes.
"""

import json

import builder_routes
import checker
import engine

_CONTRACT_COLUMN_KEYS = builder_routes._CONTRACT_COLUMN_KEYS
_keep_contract_key = builder_routes._keep_contract_key


def _sanitize_contract_name(raw):
    """Dataset name from an import: plain text, no controls, bounded."""
    if not isinstance(raw, str):
        return None
    name = "".join(
        ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127
    ).strip()
    return name[:engine.MAX_NAME] or None


def _parse_contract_import(text):
    """Parse an exported contract JSON into a validated contract.

    Accepts the export envelope or a bare contract object. Embedded
    IDs and unknown keys are dropped, the sample marker never carries
    over, and the result goes through the same validation as builder
    entry, pattern safety included. Returns (contract, error).
    """
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None, "That is not valid JSON."
    if not isinstance(payload, dict):
        return None, "Contract JSON must be an object."
    contract_in = payload.get("contract", payload)
    if not isinstance(contract_in, dict):
        return None, "Contract JSON must contain a contract object."
    columns_in = contract_in.get("columns")
    if not isinstance(columns_in, list) or not columns_in:
        return None, "A contract needs at least one column."
    columns = []
    for column in columns_in:
        if not isinstance(column, dict):
            return None, "Invalid contract column."
        cleaned = {
            key: column.get(key)
            for key in _CONTRACT_COLUMN_KEYS
            if _keep_contract_key(column, key)
        }
        for flag in ("required", "unique"):
            if cleaned[flag] is None:
                cleaned[flag] = False
        if cleaned["type"] is None:
            cleaned["type"] = "string"
        columns.append(cleaned)
    name = _sanitize_contract_name(
        payload.get("name") or contract_in.get("name")
    ) or "Imported contract"
    contract = {"name": name, "columns": columns}
    raw_rules = contract_in.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and checker.cross_rule_keys(rule.get("kind")) is not None
        and not set(rule) <= set(checker.cross_rule_keys(rule.get("kind")))
        for rule in raw_rules
    ):
        # An unknown field inside a known rule could be a newer
        # rule option; dropping it would silently change the
        # rule's meaning, so the import refuses instead.
        return None, (
            "Some cross-field rules could not be imported: a rule "
            "carries fields this version does not understand."
        )
    raw_lists = contract_in.get("expected_lists")
    lists = checker.sanitize_expected_lists(raw_lists)
    if raw_lists is not None and lists != raw_lists:
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect.
        return None, (
            "Some expected group lists could not be imported: "
            "check list names and values against the limits."
        )
    rules = checker.sanitize_cross_rules(
        raw_rules,
        {column["name"] for column in columns},
        set(lists),
    )
    if raw_rules is not None and (
        not isinstance(raw_rules, list) or len(rules) != len(raw_rules)
    ):
        return None, (
            "Some cross-field rules could not be imported: check the "
            f"rule kinds, columns, and the {engine.MAX_CROSS_RULES}-rule "
            "limit."
        )
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=name, check_patterns=True)
    except ValueError as exc:
        return None, str(exc)
    return contract, None
