"""Warning acknowledgement schema (track JZ acks split).

Extracted verbatim from acks.py; acks re-exports the name so
existing callers are unchanged. Patch it here, the canonical
module. Leaf module: imports ack_core, ack_lifecycle, and
dbconn only; never imports acks or store.
"""


import ack_core as _ack_core_module
import ack_lifecycle as _ack_lifecycle_module
import dbconn

_add_column_if_missing = dbconn.add_column_if_missing
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_utc_now = _ack_core_module._utc_now
_record_snapshot_history = (
    _ack_lifecycle_module._record_snapshot_history
)


def _init_warning_acknowledgements(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS warning_acknowledgements (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            contract_version_id INTEGER,
            column_name TEXT NOT NULL,
            rule TEXT NOT NULL,
            value TEXT,
            note TEXT,
            scope TEXT NOT NULL,
            expires_at TEXT,
            consumed_at TEXT,
            consumed_run_id INTEGER,
            revoked_at TEXT,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_warning_acks_dataset
            ON warning_acknowledgements (dataset_id, id);
        """
    )
    # Growth guard volume and one-shot alert markers. Legacy
    # acknowledgements keep NULL observed_count and ceiling, which
    # means no growth guard: they were made without a volume, so
    # they keep covering the group until they end another way.
    _add_column_if_missing(
        conn, "warning_acknowledgements", "observed_count", "INTEGER"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "ceiling", "INTEGER"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "expiry_alerted_at", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "expired_alerted_at", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "reactivated_alerted_at",
        "TEXT",
    )
    # Per-group scope for grouped rules: group_value names the one
    # group covered (column_name holds the group-by column); NULL
    # covers the whole rule as before. Latest matched volume
    # drives the near-ceiling indicator.
    _add_column_if_missing(
        conn, "warning_acknowledgements", "group_value", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "last_matched_count",
        "INTEGER",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "last_matched_run_id",
        "INTEGER",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "rule_fingerprint", "TEXT"
    )
    # Deviation bound for numeric aggregate rules, stored as
    # exact decimal text. Legacy acknowledgements keep NULL,
    # which means no deviation guard.
    _add_column_if_missing(
        conn, "warning_acknowledgements", "observed_deviation", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "deviation_bound", "TEXT"
    )
    # Per-group deviation bounds for a whole-rule group-sum
    # acknowledgement, JSON {group: {observed, bound}} as exact
    # decimal text, so one group's accepted deviation never
    # funds another group's. Groups absent from the map get the
    # floor bound only. Materiality is an owner-set percentage
    # of the expected total. backfilled_at marks a legacy
    # acknowledgement whose guards were recorded from a later
    # delivery instead of at creation.
    _add_column_if_missing(
        conn, "warning_acknowledgements",
        "deviation_bounds_by_group", "TEXT",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements",
        "materiality_percent", "TEXT",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "backfilled_at", "TEXT"
    )
    # Provisional backfill lifecycle: recorded guards are
    # provisional until backfill_provisional_until; confirming
    # or adjusting stamps backfill_confirmed_at, rolling back
    # stamps backfill_declined_at and restores unlimited terms
    # by the owner's explicit choice, so later deliveries do
    # not silently re-record what the owner rejected.
    for column in (
        "backfill_provisional_until",
        "backfill_confirmed_at",
        "backfill_declined_at",
        # Forced-review deadline for legacy acknowledgements
        # on scheduled-only datasets, with one-shot alert
        # markers for the warning and the pause.
        "review_deadline_at",
        "review_warned_at",
        "review_paused_alerted_at",
        # One owner snooze per review deadline, with the reason
        # recorded; cleared when a fresh deadline is set.
        "review_snoozed_at",
        "review_snooze_reason",
    ):
        _add_column_if_missing(
            conn, "warning_acknowledgements", column, "TEXT"
        )
    # Cadence basis snapshots: the interval, basis, window,
    # and cap/floor state in force when each operative date
    # was set, as JSON, so the dataset page can show why the
    # date is what it is even after cadence moves.
    # last_refill_at records when this acknowledgement last
    # received refill credit, so refill priority rotates to
    # the least recently credited; never-credited
    # acknowledgements queue by creation time, so a stream
    # of new acknowledgements cannot starve credited ones
    # or jump the queue by being recreated.
    for column, kind in (
        ("provisional_basis", "TEXT"),
        ("review_basis", "TEXT"),
        ("last_refill_at", "TEXT"),
    ):
        _add_column_if_missing(
            conn, "warning_acknowledgements", column, kind
        )
    # Matched volume per delivery, for the near-ceiling trend.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ack_matched_history (
            id INTEGER PRIMARY KEY,
            acknowledgement_id INTEGER NOT NULL,
            run_id INTEGER NOT NULL,
            matched_count INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ack_matched_history_ack
            ON ack_matched_history (acknowledgement_id, id);
        -- Append-only cadence snapshot history: every basis
        -- snapshot stamped or cleared, kept after the operative
        -- date and its snapshot clear, so why a date was what
        -- it was stays answerable. Basis, window, dates, and
        -- event only; never acknowledged values or group
        -- names.
        CREATE TABLE IF NOT EXISTS ack_snapshot_history (
            id INTEGER PRIMARY KEY,
            acknowledgement_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            event TEXT NOT NULL,
            basis_json TEXT,
            window_days INTEGER,
            operative_date TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ack_snapshot_history_ack
            ON ack_snapshot_history (acknowledgement_id, id);
        """)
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
            basis = _parse_cadence_basis(row["basis"])
            if not basis:
                continue
            _record_snapshot_history(
                conn, row["id"], kind, event, basis, None,
                basis.get("set_at") or _utc_now(),
            )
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
