"""Warning acknowledgement creation (track FP acks split).

Extracted verbatim from acks.py: creating warning
acknowledgements, with the cross-rule attribution helpers
creation needs. Listing and revoking moved to
ack_list_revoke.py (track HT), the creation section
helpers to ack_create_sections.py (track IZ), and the
creation body itself to ack_create_perform.py (track
TP); all are re-exported here. acks re-exports every
name here so existing callers are unchanged; patch the
creation body in ack_create_perform, section helpers in
ack_create_sections, and list/revoke in ack_list_revoke,
the canonical homes. The helper bindings below are
re-export surface only: patching a helper name on this
module replaces only that binding and does not govern
the creation body, which binds the helpers from their
canonical homes inside ack_create_perform.
Leaf module: imports ack_attribution, ack_core,
ack_create_perform,
ack_create_sections, audit, and the standard library
only.
"""

import audit as _audit_module

_audit = _audit_module._audit

import ack_core as _ack_core_module
_ACK_RULE_TO_SEVERITY_KIND = (
    _ack_core_module._ACK_RULE_TO_SEVERITY_KIND
)
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACK_MATERIALITY_PERCENT = (
    _ack_core_module.MAX_ACK_MATERIALITY_PERCENT
)
MAX_ACK_NOTE = _ack_core_module.MAX_ACK_NOTE
MAX_ACTIVE_ACKNOWLEDGEMENTS = (
    _ack_core_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
)
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_connect = _ack_core_module._connect
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
_owned_dataset = _ack_core_module._owned_dataset


# Track IS: attribution helpers live in ack_attribution.py;
# re-exported here so every existing caller is unchanged.
# Patch them in ack_attribution, the canonical module.
import ack_attribution as _ack_attribution_module
_cross_rule_attributed_columns = (
    _ack_attribution_module._cross_rule_attributed_columns
)
_warning_group_is_acknowledgeable = (
    _ack_attribution_module._warning_group_is_acknowledgeable
)


# Track IZ: creation section helpers live in
# ack_create_sections.py; re-exported here so every existing
# caller is unchanged. Patch them in ack_create_sections,
# the canonical module.
import ack_create_sections as _ack_create_sections_module
_validate_ack_request = (
    _ack_create_sections_module._validate_ack_request
)
_bind_ack_rule = _ack_create_sections_module._bind_ack_rule
_observed_ack_volume = (
    _ack_create_sections_module._observed_ack_volume
)
_ack_deviation_bounds = (
    _ack_create_sections_module._ack_deviation_bounds
)
_ack_overlap_error = (
    _ack_create_sections_module._ack_overlap_error
)


# Track TP: the creation body lives in
# ack_create_perform.py; re-exported here so every
# existing caller is unchanged. Patch it in
# ack_create_perform, the canonical module.
import ack_create_perform as _ack_create_perform_module
create_warning_acknowledgement = (
    _ack_create_perform_module.create_warning_acknowledgement
)


# Track HT: list/revoke live in ack_list_revoke.py;
# re-exported here so every existing caller is unchanged.
# Patch them in ack_list_revoke, the canonical module.
import ack_list_revoke as _ack_list_revoke_module
list_warning_acknowledgements = (
    _ack_list_revoke_module.list_warning_acknowledgements
)
revoke_warning_acknowledgement = (
    _ack_list_revoke_module.revoke_warning_acknowledgement
)
