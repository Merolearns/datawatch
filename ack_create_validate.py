"""Warning acknowledgement request validation (track JY).

Pre-database checks for create_warning_acknowledgement,
extracted from ack_create_sections.py: request validation
and rule binding. ack_create_sections re-exports both names
so existing callers are unchanged; patch them in this
module, the canonical home. Leaf module: imports
ack_attribution, ack_core, engine, and the standard
library only; never imports ack_create_sections,
ack_create, acks, or store.
"""

import engine

import ack_core as _ack_core_module
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACK_MATERIALITY_PERCENT = (
    _ack_core_module.MAX_ACK_MATERIALITY_PERCENT
)
MAX_ACK_NOTE = _ack_core_module.MAX_ACK_NOTE
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text

import ack_attribution as _ack_attribution_module
_cross_rule_attributed_columns = (
    _ack_attribution_module._cross_rule_attributed_columns
)
_warning_group_is_acknowledgeable = (
    _ack_attribution_module._warning_group_is_acknowledgeable
)


def _validate_ack_request(
    column_name, rule, value, group, note, scope,
    materiality_percent,
):
    """Validate one acknowledgement request before any database
    work. Returns (note, materiality, plain_error)."""
    if scope not in ACK_SCOPES:
        return None, None, "Pick how long the acknowledgement lasts."
    if not isinstance(column_name, str) or (
        not column_name and rule != "row_count_band"
    ):
        return None, None, "That warning group is not in the current contract."
    if value is not None and (
        not isinstance(value, str) or len(value) > 1000
    ):
        return None, None, "That warning value cannot be acknowledged."
    if group is not None and (
        not isinstance(group, str) or not group or len(group) > 1000
    ):
        return None, None, "That warning group cannot be acknowledged."
    if group is not None and rule not in engine.GROUP_KINDS:
        return None, None, (
            "Only grouped rules can be acknowledged for one "
            "group; this rule is acknowledged as a whole."
        )
    note = (note or "").strip() or None
    if note is not None and len(note) > MAX_ACK_NOTE:
        return None, None, f"Notes can have up to {MAX_ACK_NOTE} characters."
    materiality = None
    if materiality_percent is not None and str(
        materiality_percent
    ).strip() != "":
        materiality = _decimal_or_none(materiality_percent)
        if (
            materiality is None
            or materiality <= 0
            or materiality > MAX_ACK_MATERIALITY_PERCENT
        ):
            return None, None, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}."
            )
        if rule not in NUMERIC_AGGREGATE_RULES:
            return None, None, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
    return note, materiality, None


def _bind_ack_rule(
    contract, column_name, rule, value, group, rule_fingerprint,
):
    """Check the warning group is acknowledgeable under the
    contract and bind cross rules to one rule instance.
    Returns (rule_fingerprint, plain_error)."""
    if group is not None:
        acknowledgeable = any(
            isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and cross.get("group_by") == column_name
            for cross in contract.get("cross_rules") or []
        )
    else:
        acknowledgeable = _warning_group_is_acknowledgeable(
            contract, column_name, rule
        )
    if not acknowledgeable:
        return None, (
            "Only warnings can be acknowledged. That column and "
            "rule do not produce warnings under the current "
            "contract."
        )
    if rule in engine.CROSS_RULE_KINDS:
        # Bind to one rule instance. The dataset page passes
        # the fingerprint of the rule that fired; without one,
        # derive it when exactly one warning rule matches, and
        # refuse to guess between distinct rules.
        candidates = [
            cross for cross in contract.get("cross_rules") or []
            if isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and (
                cross.get("group_by") == column_name
                if group is not None
                else column_name
                in _cross_rule_attributed_columns(cross)
            )
        ]
        fingerprints = {
            engine.cross_rule_fingerprint(cross)
            for cross in candidates
        }
        if rule_fingerprint is not None:
            if rule_fingerprint not in fingerprints:
                return None, (
                    "That warning rule is not in the current "
                    "contract."
                )
        elif len(fingerprints) == 1:
            rule_fingerprint = fingerprints.pop()
        elif len(fingerprints) > 1:
            return None, (
                "More than one rule matches that warning; "
                "acknowledge it from the latest run list so "
                "the exact rule is recorded."
            )
    if rule in engine.CROSS_RULE_KINDS and value is not None:
        # A cross-field failure is a combination of columns; the
        # attributed column value alone does not identify it, so
        # cross-field acknowledgements cover the whole rule, or
        # one named group for grouped rules.
        return None, (
            "Cross-field warnings are acknowledged for the whole "
            "rule, or one group for grouped rules, not one "
            "value."
        )
    return rule_fingerprint, None
