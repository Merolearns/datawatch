"""Warning acknowledgement creation (track FP acks split).

Extracted verbatim from acks.py: creating warning
acknowledgements, with the cross-rule attribution helpers
creation needs. Listing and revoking moved to
ack_list_revoke.py (track HT) and the creation section
helpers to ack_create_sections.py (track IZ); both are
re-exported here. acks re-exports every name here so
existing callers are unchanged; patch creation names in
this module, section helpers in ack_create_sections, and
list/revoke in ack_list_revoke, the canonical homes.
Leaf module: imports ack_attribution, ack_core,
ack_create_sections, audit, timeutil, and the standard
library only.
"""

import json
from datetime import timedelta

import audit as _audit_module
import timeutil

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


def create_warning_acknowledgement(
    db_path, dataset_id, user_id, column_name, rule, value=None,
    note=None, scope="until_contract_change", run_id=None, now=None,
    group=None, rule_fingerprint=None, materiality_percent=None,
):
    """Acknowledge one warning group. value None acknowledges every
    value for the column and rule; a string acknowledges only that
    exact value. For grouped rules, group names one group whose
    warnings under the rule are covered (column_name is then the
    group-by column); group None covers the whole rule. Returns
    (ack_id, None) or (None, plain_error)."""
    note, materiality, error = _validate_ack_request(
        column_name, rule, value, group, note, scope,
        materiality_percent,
    )
    if error is not None:
        return None, error
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    # next_delivery also gets a 30-day backstop: if no delivery
    # arrives, the acknowledgement lapses instead of applying
    # unexpectedly months later.
    expires_at = (
        (now_dt + timedelta(days=30)).isoformat()
        if scope in ("days_30", "next_delivery")
        else None
    )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        contract = json.loads(row["contract_json"])
        rule_fingerprint, error = _bind_ack_rule(
            contract, column_name, rule, value, group,
            rule_fingerprint,
        )
        if error is not None:
            return None, error
        latest_id, observed_count, ceiling, error = (
            _observed_ack_volume(
                conn, dataset_id, run_id, column_name, rule,
                value, group, rule_fingerprint,
            )
        )
        if error is not None:
            return None, error
        (
            observed_deviation, deviation_bound,
            deviation_bounds_by_group,
        ) = _ack_deviation_bounds(
            conn, latest_id, column_name, rule, group,
            rule_fingerprint,
        )
        error = _ack_overlap_error(
            conn, dataset_id,
            row["current_contract_version_id"], now_iso,
            column_name, rule, value, group, rule_fingerprint,
        )
        if error is not None:
            return None, error
        ack_id = conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, contract_version_id, column_name, rule,"
            "  value, note, scope, expires_at, created_by_user_id,"
            "  created_at, observed_count, ceiling, group_value,"
            "  rule_fingerprint, observed_deviation, deviation_bound,"
            "  deviation_bounds_by_group, materiality_percent)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?)",
            (
                dataset_id,
                row["current_contract_version_id"],
                column_name,
                rule,
                value,
                note,
                scope,
                expires_at,
                user_id,
                now_iso,
                observed_count,
                ceiling,
                group,
                rule_fingerprint,
                (
                    _decimal_text(observed_deviation)
                    if observed_deviation is not None else None
                ),
                (
                    _decimal_text(deviation_bound)
                    if deviation_bound is not None else None
                ),
                (
                    _deviation_bounds_by_group_text(
                        deviation_bounds_by_group
                    )
                    if deviation_bounds_by_group else None
                ),
                (
                    _decimal_text(materiality)
                    if materiality is not None else None
                ),
            ),
        ).lastrowid
        _audit(
            conn,
            "warning_acknowledged",
            "Warning group acknowledged",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=scope,
            value_specific=value is not None,
            group_specific=group is not None,
            has_note=note is not None,
            observed_count=observed_count,
            ceiling=ceiling,
            deviation_bounded=deviation_bound is not None,
            materiality_set=materiality is not None,
        )
        return ack_id, None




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
