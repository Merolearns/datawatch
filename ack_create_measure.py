"""Warning acknowledgement observation measure phase (track UV).

Extracted from ack_create_perform.py: the middle phase of
create_warning_acknowledgement, which measures the
observed warning volume on the latest run, computes the
deviation bounds for the matched warnings, and refuses
the request when an active acknowledgement already
covers the same warning group. The resident keeps the
request validation, the dataset and rule binding, the
row insert, and the audit entry; this leaf only gathers
the facts the insert records. Returns (observed_count,
ceiling, observed_deviation, deviation_bound,
deviation_bounds_by_group, error); on a refusal the
first five are None and error is the plain refusal the
resident returns unchanged.

Patch asymmetry: the leaf resolves the three helpers
(_observed_ack_volume, _ack_deviation_bounds,
_ack_overlap_error) through the ack_create_perform
module object at call time, so patching any of them on
ack_create_perform governs this phase exactly as it
governed the inline block (the track TP governance pin
keeps passing); patching a helper name on this leaf
does nothing, because the leaf binds none of them.
Patch the measure phase itself here, in
ack_create_measure. The helpers stay in their canonical
homes (ack_create_sections and ack_deviation_bounds),
reached through ack_create_perform's bindings, which
are the identical objects.

The moved block was previously inline inside
create_warning_acknowledgement and not picklable by
path; this function pickles under the
ack_create_measure path, which did not exist before.
No application module uses pickle at runtime
(grep-verified; tests only, in process), and no
persisted function pickles are known in the app.
Leaf module: defines the measure function, then
imports ack_create_perform at the bottom to resolve
the helpers through it at call time; imports nothing
else.
"""


def _measure_ack_observations(
    conn, dataset_id, run_id, column_name, rule, value,
    group, rule_fingerprint, contract_version_id, now_iso,
):
    """Measure one acknowledgement request against the
    latest run: observed volume and ceiling, deviation
    bounds, and the overlap refusal. Returns
    (observed_count, ceiling, observed_deviation,
    deviation_bound, deviation_bounds_by_group, error);
    error is None on success."""
    latest_id, observed_count, ceiling, error = (
        _ack_create_perform_module._observed_ack_volume(
            conn, dataset_id, run_id, column_name, rule,
            value, group, rule_fingerprint,
        )
    )
    if error is not None:
        return None, None, None, None, None, error
    (
        observed_deviation, deviation_bound,
        deviation_bounds_by_group,
    ) = _ack_create_perform_module._ack_deviation_bounds(
        conn, latest_id, column_name, rule, group,
        rule_fingerprint,
    )
    error = _ack_create_perform_module._ack_overlap_error(
        conn, dataset_id, contract_version_id, now_iso,
        column_name, rule, value, group, rule_fingerprint,
    )
    if error is not None:
        return None, None, None, None, None, error
    return (
        observed_count, ceiling, observed_deviation,
        deviation_bound, deviation_bounds_by_group, None,
    )


# ack_create_perform is imported at the bottom, after
# the function above is defined, so this leaf can
# resolve the helpers through the resident module
# object at call time (do not move this import to the
# top: ack_create_perform imports this leaf near its
# own top, and the helpers are read off it per call).
import ack_create_perform as _ack_create_perform_module
