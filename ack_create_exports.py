"""Create bindings (track TX).

The track FP group of the acks facade lives here: the
five names acks binds from ack_create (the cross-rule
attributed columns helper, the warning group
acknowledgeable check, the acknowledgement creation
entry point, and the list and revoke entry points).
acks re-exports every name here so existing callers
are unchanged, and store keeps resolving them through
acks; the identity chain leaf to canonical to acks to
store holds at every hop. Patch the bodies in their
canonical modules (ack_attribution for the two
helpers, ack_create_perform for creation, and
ack_list_revoke for list and revoke), reached through
ack_create; this module only binds the identical
objects. Patching a name here or on acks replaces
only that facade binding and does not rebind the
others. Leaf module: imports ack_create only. The
full transitive closure of ack_create (ack_active,
ack_attribution, ack_cadence, ack_core,
ack_create_perform, ack_create_sections,
ack_create_validate, ack_deviation,
ack_deviation_bounds, ack_growth, ack_list_revoke,
ack_matcher and its leaves, audit,
column_value_checks, contract_semantics,
contract_shape, contract_validation, the cross
modules, csv_parsing, dbconn, decimal_commas,
engine, expected_group_validation, expected_groups,
guard_metadata, the json modules, parser_caps,
parsers, primitives, redos and its leaves,
row_validation, text_intake, timeutil,
violation_counts, violation_counts_reallocate,
violation_metadata, and xlsx_parsers) never imports
acks or store, so no cycle.
"""

import ack_create as _ack_create_module

_cross_rule_attributed_columns = (
    _ack_create_module._cross_rule_attributed_columns
)
_warning_group_is_acknowledgeable = (
    _ack_create_module._warning_group_is_acknowledgeable
)
create_warning_acknowledgement = (
    _ack_create_module.create_warning_acknowledgement
)
list_warning_acknowledgements = (
    _ack_create_module.list_warning_acknowledgements
)
revoke_warning_acknowledgement = (
    _ack_create_module.revoke_warning_acknowledgement
)
