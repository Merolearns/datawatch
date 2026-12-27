"""Warning acknowledgement creation body (track TP).

Extracted verbatim from ack_create.py:
create_warning_acknowledgement, the entry point that
validates one acknowledgement request, measures the
observed warning volume and deviation on the latest run,
refuses overlaps, inserts the acknowledgement row, and
writes its audit entry. ack_create re-exports the
function so every existing caller is unchanged; patch
the creation body in this module, the canonical home.
The helpers stay in their canonical homes: request
validation and rule binding in ack_create_validate,
observed volume and the overlap check in
ack_create_sections, deviation bounds in
ack_deviation_bounds, and the core bindings in ack_core.
Patch asymmetry: this module binds the helpers from
their canonical homes at import, so patching a helper
name on ack_create no longer governs the body (zero
existing patch sites, grep-verified); patch the
canonical home instead. The moved function pickles
under this module path, which did not exist before;
old-path pickles resolve through the ack_create
re-export, but new-path pickles would not unpickle on
a pre-TP rollback build. No application module uses
pickle at runtime (grep-verified; tests only, in
process), and no persisted function pickles are known
in the app. The function's module home is now this
module, so tracebacks and logging group it here.
Leaf module: imports
ack_create_sections, ack_create_validate,
ack_deviation_bounds, ack_core, audit, timeutil, and
the standard library only; never imports ack_create,
acks, or store.
Track UV: the observation measure phase (observed
volume, deviation bounds, and the overlap refusal)
moved into ack_create_measure.py as
_measure_ack_observations, bound above; the leaf
resolves the three helpers through this module at
call time, so patching _observed_ack_volume,
_ack_deviation_bounds, or _ack_overlap_error here
governs the phase exactly as before.
"""

import json
from datetime import timedelta

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
_owned_dataset = _ack_core_module._owned_dataset


# Track JY: request validation and rule binding live in
# ack_create_validate.py; bound here from the canonical
# home. Patch them in ack_create_validate.
import ack_create_validate as _ack_create_validate_module
_validate_ack_request = (
    _ack_create_validate_module._validate_ack_request
)
_bind_ack_rule = _ack_create_validate_module._bind_ack_rule


# Track IZ: observed volume and the overlap check live
# in ack_create_sections.py; bound here from the
# canonical home. Patch them in ack_create_sections.
import ack_create_sections as _ack_create_sections_module
_observed_ack_volume = (
    _ack_create_sections_module._observed_ack_volume
)
_ack_overlap_error = (
    _ack_create_sections_module._ack_overlap_error
)


# Track OE: the deviation bound computation lives in
# ack_deviation_bounds.py; bound here from the canonical
# home. Patch it in ack_deviation_bounds.
import ack_deviation_bounds as _ack_deviation_bounds_module
_ack_deviation_bounds = (
    _ack_deviation_bounds_module._ack_deviation_bounds
)


# Track UV: the observation measure phase (observed
# volume, deviation bounds, overlap refusal) lives in
# ack_create_measure.py; bound here from the canonical
# home. The leaf resolves the three helpers through
# this module at call time, so the helper bindings
# above stay the patch surface for the phase. Patch
# the phase itself in ack_create_measure.
import ack_create_measure as _ack_create_measure_module
_measure_ack_observations = (
    _ack_create_measure_module._measure_ack_observations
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
        (
            observed_count, ceiling, observed_deviation,
            deviation_bound, deviation_bounds_by_group,
            error,
        ) = _measure_ack_observations(
            conn, dataset_id, run_id, column_name, rule,
            value, group, rule_fingerprint,
            row["current_contract_version_id"], now_iso,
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
