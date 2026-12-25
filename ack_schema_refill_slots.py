"""Acknowledgement refill slot schema (track SG ack schema split).

Extracted verbatim from ack_schema.py: the persisted refill
queue table and its seed from acknowledgement refill stamps.
ack_schema re-exports the name so existing callers are
unchanged. Patch it here, the canonical module. Leaf module:
imports nothing; never imports ack_schema, acks, or store.
"""


def _init_ack_refill_slots(conn) -> None:
    # Persisted refill queue time per rule identity, so the
    # slot clock is monotonic: removing, expiring, or revoking
    # the newest member cannot restore an older queue time,
    # and a reactivated member rejoins at the slot stamp.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ack_refill_slots (
            dataset_id INTEGER NOT NULL,
            column_name TEXT NOT NULL,
            rule TEXT NOT NULL,
            queue_time TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (dataset_id, column_name, rule)
        );
        """)
    conn.execute(
        "INSERT INTO ack_refill_slots"
        " (dataset_id, column_name, rule, queue_time, updated_at)"
        " SELECT dataset_id, column_name, rule,"
        " MAX(last_refill_at), MAX(last_refill_at)"
        " FROM warning_acknowledgements"
        " WHERE last_refill_at IS NOT NULL"
        " GROUP BY dataset_id, column_name, rule"
        " ON CONFLICT (dataset_id, column_name, rule) DO UPDATE"
        " SET queue_time = max(queue_time, excluded.queue_time),"
        " updated_at = max(updated_at, excluded.updated_at)"
    )
