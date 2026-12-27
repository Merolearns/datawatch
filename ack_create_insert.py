"""Warning acknowledgement row insert and audit (track VA).

Extracted from ack_create_perform.py: the final phase of
create_warning_acknowledgement, which inserts the
acknowledgement row with the measured facts converted
to their stored text forms and writes the audit entry
recording the acknowledgement. The resident keeps the
request validation, the expiry computation, the dataset
and rule binding, and the measure phase; this leaf only
records the finished acknowledgement on the resident's
open transaction. Returns the new acknowledgement id.

Patch asymmetry: the leaf resolves the stored-text
converters and the audit writer (_decimal_text,
_deviation_bounds_by_group_text, _audit) through the
ack_create_perform module object at call time, so
patching any of them on ack_create_perform governs this
phase exactly as it governed the inline block; patching
a helper name on this leaf does nothing, because the
leaf binds none of them. Patch the insert phase itself
here, in ack_create_insert. The helpers stay in their
canonical homes (ack_core and audit), reached through
ack_create_perform's bindings, which are the identical
objects.

The moved block was previously inline inside
create_warning_acknowledgement and not picklable by
path; this function pickles under the ack_create_insert
path, which did not exist before. No application module
uses pickle at runtime (grep-verified; tests only, in
process), and no persisted function pickles are known
in the app.
Leaf module: defines the insert function, then imports
ack_create_perform at the bottom to resolve the helpers
through it at call time; imports nothing else.
"""


def _insert_acknowledgement(
    conn, dataset_id, user_id, row, column_name, rule,
    value, note, scope, expires_at, now_iso,
    observed_count, ceiling, group, rule_fingerprint,
    observed_deviation, deviation_bound,
    deviation_bounds_by_group, materiality,
):
    """Insert one measured acknowledgement row and its
    audit entry. row is the owned dataset row the
    resident bound the request against; its current
    contract version and workspace are read here, at the
    same points the inline block read them. Returns the
    new acknowledgement id."""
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
                _ack_create_perform_module._decimal_text(
                    observed_deviation
                )
                if observed_deviation is not None else None
            ),
            (
                _ack_create_perform_module._decimal_text(
                    deviation_bound
                )
                if deviation_bound is not None else None
            ),
            (
                _ack_create_perform_module
                ._deviation_bounds_by_group_text(
                    deviation_bounds_by_group
                )
                if deviation_bounds_by_group else None
            ),
            (
                _ack_create_perform_module._decimal_text(
                    materiality
                )
                if materiality is not None else None
            ),
        ),
    ).lastrowid
    _ack_create_perform_module._audit(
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
    return ack_id


# ack_create_perform is imported at the bottom, after
# the function above is defined, so this leaf can
# resolve the helpers through the resident module
# object at call time (do not move this import to the
# top: ack_create_perform imports this leaf near its
# own top, and the helpers are read off it per call).
import ack_create_perform as _ack_create_perform_module
