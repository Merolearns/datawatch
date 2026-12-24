"""Warning acknowledgement creation sections (track IZ).

Section helpers for create_warning_acknowledgement, extracted
from ack_create.py: observed volume and the overlap check.
The deviation bound computation lives in
ack_deviation_bounds.py (track OE) and request validation
and rule binding live in ack_create_validate.py (track
JY); both are re-exported here. ack_create re-exports
every name here so existing callers are unchanged; patch
section helpers in this module, the canonical home,
validation helpers in ack_create_validate, and the
deviation bounds in ack_deviation_bounds. Leaf module:
imports ack_core, ack_create_validate, ack_deviation_bounds,
ack_matcher, and the standard library only; never imports
ack_create, acks, or store.
"""

import json
import ack_core as _ack_core_module
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACTIVE_ACKNOWLEDGEMENTS = (
    _ack_core_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
)
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
ack_ceiling_for = _ack_core_module.ack_ceiling_for
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active

# Track JY: request validation and rule binding live in
# ack_create_validate.py; re-exported here so every existing
# caller is unchanged. Patch them in ack_create_validate,
# the canonical module.
import ack_create_validate as _ack_create_validate_module
_validate_ack_request = (
    _ack_create_validate_module._validate_ack_request
)
_bind_ack_rule = _ack_create_validate_module._bind_ack_rule

# Track OE: the deviation bound computation lives in
# ack_deviation_bounds.py; re-exported here so every
# existing caller is unchanged. Patch it in
# ack_deviation_bounds, the canonical module.
import ack_deviation_bounds as _ack_deviation_bounds_module
_ack_deviation_bounds = (
    _ack_deviation_bounds_module._ack_deviation_bounds
)


def _observed_ack_volume(
    conn, dataset_id, run_id, column_name, rule, value, group,
    rule_fingerprint,
):
    """Confirm the warning was observed on the latest run and
    measure its volume. Returns (latest_run_id,
    observed_count, ceiling, plain_error)."""
    # The group must have been observed on the latest run:
    # pre-acknowledging unseen warnings would let a contract
    # pass sight unseen.
    latest = conn.execute(
        "SELECT id, violation_metadata_json FROM runs"
        " WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()
    if latest is None or (run_id is not None and latest["id"] != run_id):
        return None, None, None, (
            "A newer run has arrived since this warning list. "
            "Review the latest run before acknowledging."
        )
    if group is not None:
        observed_count = conn.execute(
            "SELECT COUNT(*) FROM violations WHERE run_id = ?"
            " AND rule = ? AND severity = 'warning'"
            " AND group_by = ? AND group_value = ?"
            " AND (? IS NULL OR rule_fingerprint = ?)",
            (
                latest["id"], rule, column_name, group,
                rule_fingerprint, rule_fingerprint,
            ),
        ).fetchone()[0]
    else:
        observed_count = conn.execute(
            "SELECT COUNT(*) FROM violations WHERE run_id = ?"
            " AND (column_name = ?"
            "      OR (? = '' AND column_name IS NULL))"
            " AND rule = ?"
            " AND severity = 'warning'"
            " AND (? IS NULL OR value = ?)"
            " AND (? IS NULL OR rule_fingerprint = ?)",
            (
                latest["id"], column_name, column_name, rule,
                value, value, rule_fingerprint, rule_fingerprint,
            ),
        ).fetchone()[0]
    if not observed_count:
        return None, None, None, (
            "That warning was not on the latest run, so it "
            "cannot be acknowledged yet."
        )
    # Growth guard volume: the count on the run the owner
    # reviewed. The retained violation list is capped, so for
    # an all-values acknowledgement use the run's exact group
    # summary when it is larger; a value-specific count can
    # still understate a truncated group, which the ceiling
    # headroom and the raise control cover.
    if (
        value is None and group is None
        and latest["violation_metadata_json"]
    ):
        try:
            summary = json.loads(
                latest["violation_metadata_json"]
            ).get("violations_summary", [])
        except ValueError:
            summary = []
        exact = sum(
            group.get("count", 0)
            for group in summary
            if group.get("rule") == rule
            and group.get("severity") == "warning"
            and (group.get("column") or "") == column_name
        )
        observed_count = max(observed_count, exact)
    ceiling = ack_ceiling_for(observed_count)
    return latest["id"], observed_count, ceiling, None


def _ack_overlap_error(
    conn, dataset_id, contract_version_id, now_iso,
    column_name, rule, value, group, rule_fingerprint,
):
    """Refuse when the active acknowledgement cap is reached or
    an active acknowledgement already overlaps. Returns a
    plain error or None."""
    existing = conn.execute(
        "SELECT * FROM warning_acknowledgements WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchall()
    active = [
        ack for ack in existing
        if _ack_is_active(
            ack, contract_version_id, now_iso
        )
    ]
    if len(active) >= MAX_ACTIVE_ACKNOWLEDGEMENTS:
        return (
            "This dataset already has "
            f"{MAX_ACTIVE_ACKNOWLEDGEMENTS} active warning "
            "acknowledgements. Revoke one first."
        )
    for ack in active:
        if ack["rule"] != rule:
            continue
        if (
            ack["rule_fingerprint"] is not None
            and rule_fingerprint is not None
            and ack["rule_fingerprint"] != rule_fingerprint
        ):
            continue
        ack_group = ack["group_value"]
        if group is not None or ack_group is not None:
            # A per-group acknowledgement covers that group's
            # warnings under the rule however they are
            # attributed, so it overlaps a whole-rule
            # acknowledgement for the same rule and a
            # per-group one for the same group. Different
            # groups never overlap.
            if group is not None and ack_group == group:
                return (
                    "That group's warnings are already "
                    "acknowledged."
                )
            if group is None or ack_group is None:
                existing_scope = (
                    f"group {ack['column_name']} "
                    f"{ack_group!r} only"
                    if ack_group is not None
                    else "the whole rule"
                )
                return (
                    "An overlapping acknowledgement already "
                    f"covers part of that warning group "
                    f"({ack['column_name']} {rule}, "
                    f"{existing_scope}). Revoke it in the "
                    "acknowledgements list below first."
                )
            continue
        if ack["column_name"] != column_name:
            continue
        if ack["value"] == value:
            return "That warning is already acknowledged."
        if ack["value"] is None or value is None:
            return (
                "An overlapping acknowledgement already covers "
                "part of that warning group. Revoke it first."
            )
    return None
