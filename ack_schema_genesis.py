"""Acknowledgement snapshot history genesis (track TO).

Extracted from ack_schema.py: the genesis backfill that
gives acknowledgements whose cadence snapshot predates the
snapshot history table one opening history row, stamped
with the snapshot's own set_at. ack_schema re-exports the
name so existing callers are unchanged. Patch it here for
the genesis body; patch the collaborators on ack_schema,
the canonical module: this leaf resolves
_parse_cadence_basis, _record_snapshot_history, and
_utc_now through the ack_schema module object at call
time. Leaf module: imports ack_schema only, after its
function definition below; never imports acks or store.
"""


def _backfill_snapshot_genesis(conn) -> None:
    # Genesis: acknowledgements whose snapshot predates the
    # history table get one opening row stamped with the
    # snapshot's own set_at, so history does not look
    # complete while beginning mid-life. Idempotent.
    for kind, column, event in (
        ("provisional", "provisional_basis",
         "provisional_recorded"),
        ("review", "review_basis", "review_deadline_set"),
    ):
        for row in conn.execute(
            f"SELECT id, {column} AS basis"
            " FROM warning_acknowledgements"
            f" WHERE {column} IS NOT NULL"
            " AND id NOT IN (SELECT acknowledgement_id"
            "  FROM ack_snapshot_history WHERE kind = ?)",
            (kind,),
        ).fetchall():
            basis = _ack_schema_module._parse_cadence_basis(
                row["basis"]
            )
            if not basis:
                continue
            _ack_schema_module._record_snapshot_history(
                conn, row["id"], kind, event, basis, None,
                basis.get("set_at")
                or _ack_schema_module._utc_now(),
            )


# Imported after the function definition on purpose: the
# collaborators live on ack_schema, which imports this
# leaf, so the leaf resolves them through the ack_schema
# module object at call time. Do not move this import.
import ack_schema as _ack_schema_module
