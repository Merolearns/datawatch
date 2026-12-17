"""Warning acknowledgements (track EK store split phase 2).

Extracted verbatim from store.py; store re-exports every name here
so existing callers are unchanged. Constants and pure helpers live
in ack_core.py (track FI), allocation/refill in
ack_allocation.py (track FJ), and the matcher in
ack_matcher.py (track FL), lifecycle/backfill in
ack_lifecycle.py (track FN), and create/list/revoke in
ack_create.py (track FP), re-exported below; patch them
there. Leaf module: imports ack_core, ack_allocation,
ack_matcher, ack_lifecycle, ack_create, dbconn, timeutil,
audit, and the standard library only.
"""

from datetime import timedelta

import audit as _audit_module
import dbconn
import timeutil

_audit = _audit_module._audit
_add_column_if_missing = dbconn.add_column_if_missing

# Track FI: constants and pure helpers live in ack_core.py;
# re-exported here so every existing caller is unchanged.
import ack_core as _ack_core_module
REFILL_SLOT_ORPHAN_DAYS = _ack_core_module.REFILL_SLOT_ORPHAN_DAYS
_utc_now = _ack_core_module._utc_now
_connect = _ack_core_module._connect
_is_sample_contract = _ack_core_module._is_sample_contract
_is_sample_contract_json = _ack_core_module._is_sample_contract_json
_owned_dataset = _ack_core_module._owned_dataset
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACTIVE_ACKNOWLEDGEMENTS = _ack_core_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
MAX_ACK_NOTE = _ack_core_module.MAX_ACK_NOTE
ACK_GROWTH_MULTIPLIER = _ack_core_module.ACK_GROWTH_MULTIPLIER
ACK_GROWTH_HEADROOM = _ack_core_module.ACK_GROWTH_HEADROOM
MAX_ACK_CEILING = _ack_core_module.MAX_ACK_CEILING
ACK_EXPIRY_WARNING_DAYS = _ack_core_module.ACK_EXPIRY_WARNING_DAYS
ACK_ALERT_RECENT_DAYS = _ack_core_module.ACK_ALERT_RECENT_DAYS
ACK_NEAR_CEILING_SHARE = _ack_core_module.ACK_NEAR_CEILING_SHARE
MAX_ACK_AGGREGATE_CAP = _ack_core_module.MAX_ACK_AGGREGATE_CAP
ACK_DEVIATION_MULTIPLIER = _ack_core_module.ACK_DEVIATION_MULTIPLIER
ACK_DEVIATION_FLOOR = _ack_core_module.ACK_DEVIATION_FLOOR
MAX_ACK_DEVIATION_BOUND = _ack_core_module.MAX_ACK_DEVIATION_BOUND
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
MAX_ACK_MATERIALITY_PERCENT = _ack_core_module.MAX_ACK_MATERIALITY_PERCENT
ACK_MATCHED_HISTORY_KEEP = _ack_core_module.ACK_MATCHED_HISTORY_KEEP
ACK_MATCHED_TREND_SHOW = _ack_core_module.ACK_MATCHED_TREND_SHOW
ACK_SNAPSHOT_HISTORY_SHOW = _ack_core_module.ACK_SNAPSHOT_HISTORY_SHOW
ACK_SNAPSHOT_HISTORY_KEEP = _ack_core_module.ACK_SNAPSHOT_HISTORY_KEEP
ACK_BACKFILL_PROVISIONAL_DAYS = _ack_core_module.ACK_BACKFILL_PROVISIONAL_DAYS
ACK_REVIEW_DEADLINE_DAYS = _ack_core_module.ACK_REVIEW_DEADLINE_DAYS
ACK_REVIEW_WARNING_DAYS = _ack_core_module.ACK_REVIEW_WARNING_DAYS
ACK_PROVISIONAL_MAX_DAYS = _ack_core_module.ACK_PROVISIONAL_MAX_DAYS
ACK_REVIEW_MAX_DAYS = _ack_core_module.ACK_REVIEW_MAX_DAYS
ACK_CADENCE_HEADROOM_DAYS = _ack_core_module.ACK_CADENCE_HEADROOM_DAYS
MAX_EXPECTED_INTERVAL_DAYS = _ack_core_module.MAX_EXPECTED_INTERVAL_DAYS
ack_window_days = _ack_core_module.ack_window_days
dataset_delivery_interval_days = _ack_core_module.dataset_delivery_interval_days
ack_cadence_windows = _ack_core_module.ack_cadence_windows
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_ceiling_for = _ack_core_module.ack_ceiling_for
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for
_parse_deviation_bounds_by_group = _ack_core_module._parse_deviation_bounds_by_group
_deviation_bounds_by_group_text = _ack_core_module._deviation_bounds_by_group_text
ack_aggregate_cap_for = _ack_core_module.ack_aggregate_cap_for
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_review_paused = _ack_core_module.ack_review_paused
ack_aggregate_deviation_cap_for = _ack_core_module.ack_aggregate_deviation_cap_for
_ACK_RULE_TO_SEVERITY_KIND = _ack_core_module._ACK_RULE_TO_SEVERITY_KIND

# Track FJ: allocation and refill live in ack_allocation.py;
# re-exported here so every existing caller is unchanged.
# Patch them in ack_allocation, the canonical module.
import ack_allocation as _ack_allocation_module
set_ack_aggregate_cap = _ack_allocation_module.set_ack_aggregate_cap
ack_refill_slot_times = _ack_allocation_module.ack_refill_slot_times
ack_refill_queue = _ack_allocation_module.ack_refill_queue
expire_orphan_refill_slots = (
    _ack_allocation_module.expire_orphan_refill_slots
)
record_ack_matched_counts = (
    _ack_allocation_module.record_ack_matched_counts
)
set_ack_aggregate_deviation_cap = (
    _ack_allocation_module.set_ack_aggregate_deviation_cap
)

# Track FL: the matcher lives in ack_matcher.py; re-exported
# here so every existing caller is unchanged. Patch them in
# ack_matcher, the canonical module.
import ack_matcher as _ack_matcher_module
_ack_status = _ack_matcher_module._ack_status
_ack_is_active = _ack_matcher_module._ack_is_active
active_warning_acknowledgements = (
    _ack_matcher_module.active_warning_acknowledgements
)
warning_acknowledgement_matcher = (
    _ack_matcher_module.warning_acknowledgement_matcher
)

# Track FN: lifecycle and backfill live in ack_lifecycle.py;
# re-exported here so every existing caller is unchanged.
# Patch them in ack_lifecycle, the canonical module.
import ack_lifecycle as _ack_lifecycle_module
_record_snapshot_history = (
    _ack_lifecycle_module._record_snapshot_history
)
_provisional_ack = _ack_lifecycle_module._provisional_ack
backfill_legacy_acknowledgements = (
    _ack_lifecycle_module.backfill_legacy_acknowledgements
)
confirm_backfill_acknowledgement = (
    _ack_lifecycle_module.confirm_backfill_acknowledgement
)
adjust_backfill_acknowledgement = (
    _ack_lifecycle_module.adjust_backfill_acknowledgement
)
rollback_backfill_acknowledgement = (
    _ack_lifecycle_module.rollback_backfill_acknowledgement
)
provisional_backfills_expiring = (
    _ack_lifecycle_module.provisional_backfills_expiring
)
confirm_expired_provisional_backfills = (
    _ack_lifecycle_module.confirm_expired_provisional_backfills
)
set_ack_review_deadline = (
    _ack_lifecycle_module.set_ack_review_deadline
)
mark_ack_review_alerted = (
    _ack_lifecycle_module.mark_ack_review_alerted
)
snooze_ack_review_deadline = (
    _ack_lifecycle_module.snooze_ack_review_deadline
)
clear_ack_review_deadline = (
    _ack_lifecycle_module.clear_ack_review_deadline
)
set_dataset_archived = _ack_lifecycle_module.set_dataset_archived
ack_review_queue = _ack_lifecycle_module.ack_review_queue
near_ceiling_acknowledgements = (
    _ack_lifecycle_module.near_ceiling_acknowledgements
)
upcoming_ack_expiries = _ack_lifecycle_module.upcoming_ack_expiries
latest_warning_groups = _ack_lifecycle_module.latest_warning_groups

# Track FP: create/list/revoke live in ack_create.py;
# re-exported here so every existing caller is unchanged.
# Patch them in ack_create, the canonical module.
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


def raise_acknowledgement_ceiling(
    db_path, ack_id, dataset_id, user_id, ceiling, now=None
):
    """Raise one active acknowledgement's growth ceiling, or set
    one explicitly on a legacy acknowledgement before its
    backfill delivery. Owner only. Returns (True, None) or
    (False, plain_error). Audit-logged with counts only."""
    if (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or ceiling < 1
        or ceiling > MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{MAX_ACK_CEILING:,}."
        )
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        current = ack["ceiling"]
        if current is not None and ceiling <= current:
            return False, (
                f"The ceiling is already {current:,}. Enter a "
                "larger number to raise it."
            )
        fully_bounded = (
            ack["rule"] not in NUMERIC_AGGREGATE_RULES
            or ack["deviation_bound"] is not None
        )
        conn.execute(
            "UPDATE warning_acknowledgements SET ceiling = ?,"
            " backfill_declined_at = NULL,"
            " review_deadline_at = CASE WHEN ?"
            "   THEN NULL ELSE review_deadline_at END,"
            " review_warned_at = CASE WHEN ?"
            "   THEN NULL ELSE review_warned_at END,"
            " review_paused_alerted_at = CASE WHEN ?"
            "   THEN NULL ELSE review_paused_alerted_at END,"
            " review_snoozed_at = CASE WHEN ?"
            "   THEN NULL ELSE review_snoozed_at END,"
            " review_snooze_reason = CASE WHEN ?"
            "   THEN NULL ELSE review_snooze_reason END"
            " WHERE id = ?",
            (
                ceiling,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_ceiling_raised",
            "Warning acknowledgement ceiling raised",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=current,
            ceiling=ceiling,
        )
        return True, None


def raise_acknowledgement_deviation_bound(
    db_path, ack_id, dataset_id, user_id, bound, now=None
):
    """Raise one active acknowledgement's deviation bound. Owner
    only. Returns (True, None) or (False, plain_error). The raise
    is audit-logged with the bounds the owner set."""
    parsed = _decimal_or_none(bound)
    if (
        parsed is None
        or parsed <= 0
        or parsed > MAX_ACK_DEVIATION_BOUND
    ):
        return False, (
            "The deviation bound must be a number above 0 and at "
            f"most {_decimal_text(MAX_ACK_DEVIATION_BOUND)}."
        )
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        current = _decimal_or_none(ack["deviation_bound"])
        if current is None and ack["rule"] not in (
            NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound to "
                "raise."
            )
        if current is not None and parsed <= current:
            return False, (
                f"The deviation bound is already "
                f"{_decimal_text(current)}. Enter a larger number "
                "to raise it."
            )
        per_group = _parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        if per_group:
            per_group = {
                name: (observed, max(bound, parsed))
                for name, (observed, bound) in per_group.items()
            }
        fully_bounded = ack["ceiling"] is not None
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET deviation_bound = ?,"
            "     deviation_bounds_by_group = ?,"
            "     backfill_declined_at = NULL,"
            "     review_deadline_at = CASE WHEN ?"
            "       THEN NULL ELSE review_deadline_at END,"
            "     review_warned_at = CASE WHEN ?"
            "       THEN NULL ELSE review_warned_at END,"
            "     review_paused_alerted_at = CASE WHEN ?"
            "       THEN NULL ELSE review_paused_alerted_at END,"
            "     review_snoozed_at = CASE WHEN ?"
            "       THEN NULL ELSE review_snoozed_at END,"
            "     review_snooze_reason = CASE WHEN ?"
            "       THEN NULL ELSE review_snooze_reason END"
            " WHERE id = ?",
            (
                _decimal_text(parsed),
                (
                    _deviation_bounds_by_group_text(per_group)
                    if per_group
                    else ack["deviation_bounds_by_group"]
                ),
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_deviation_bound_raised",
            "Warning acknowledgement deviation bound raised",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_deviation_bound=(
                _decimal_text(current)
                if current is not None else None
            ),
            deviation_bound=_decimal_text(parsed),
        )
        return True, None


def claim_next_delivery_acknowledgements(db_path, ack_ids):
    """Atomically claim next-delivery acknowledgements for the
    delivery being validated. Returns the ids this delivery won;
    a concurrent delivery that loses the claim does not get the
    benefit. The run id is attached after the run is saved."""
    claimed = []
    if not ack_ids:
        return claimed
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            cur = conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_at = ?"
                " WHERE id = ? AND consumed_at IS NULL"
                " AND revoked_at IS NULL"
                " AND scope = 'next_delivery'",
                (_utc_now(), ack_id),
            )
            if cur.rowcount:
                claimed.append(ack_id)
    return claimed


def consume_next_delivery_acknowledgements(db_path, ack_ids, run_id):
    """Attach the claiming delivery's run id to claimed
    next-delivery acknowledgements and audit the consumption
    (metadata only: acknowledgement and run ids)."""
    if not ack_ids:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            ack = conn.execute(
                "SELECT a.dataset_id, d.user_id, d.workspace_id"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ? AND a.consumed_run_id IS NULL"
                " AND a.scope = 'next_delivery'",
                (ack_id,),
            ).fetchone()
            if ack is None:
                continue
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_run_id = ? WHERE id = ?",
                (run_id, ack_id),
            )
            _audit(
                conn,
                "warning_acknowledgement_consumed",
                "Next-delivery warning acknowledgement consumed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack_id,
                run_id=run_id,
            )


def renew_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Extend an active 30-day acknowledgement by 30 more days
    from now, so an expiry alert is actionable before the warning
    floods back. Clears the expiry alert markers so the new
    expiry warns again. Owner only, audit-logged. Returns
    (True, None) or (False, plain_error)."""
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        if ack["scope"] != "days_30":
            return False, (
                "Only 30-day acknowledgements can be renewed. "
                "Revoke and acknowledge again to change the scope."
            )
        expires_at = (now_dt + timedelta(days=30)).isoformat()
        conn.execute(
            "UPDATE warning_acknowledgements SET expires_at = ?,"
            " expiry_alerted_at = NULL, expired_alerted_at = NULL"
            " WHERE id = ?",
            (expires_at, ack_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_renewed",
            "Warning acknowledgement renewed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=ack["scope"],
        )
        return True, None


_ACK_ALERT_MARKERS = {
    "expiring": "expiry_alerted_at",
    "expired": "expired_alerted_at",
    "reactivated": "reactivated_alerted_at",
}


def acknowledgement_alert_candidates(db_path):
    """Acknowledgements that may need an expiry or reactivation
    alert: not revoked, not consumed, with the dataset facts the
    scheduler needs to judge and route the alert. Sample datasets
    are excluded; their warnings are onboarding help."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name, d.user_id,"
            " d.workspace_id, d.contract_json,"
            " d.current_contract_version_id,"
            " v.created_at AS current_version_created_at,"
            " sc.enabled AS schedule_enabled,"
            " ds.source_url AS source_url,"
            " d.archived_at AS archived_at"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " LEFT JOIN contract_versions v"
            "   ON v.id = d.current_contract_version_id"
            " LEFT JOIN schedules sc ON sc.dataset_id = d.id"
            " LEFT JOIN dataset_settings ds"
            "   ON ds.dataset_id = d.id"
            " WHERE a.revoked_at IS NULL AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id"
        ).fetchall()
    return [
        dict(row)
        for row in rows
        if not _is_sample_contract_json(row["contract_json"])
    ]


def mark_acknowledgement_alerted(db_path, ack, kind, now=None):
    """Record that one lifecycle alert fired for an acknowledgement,
    exactly once per kind. Returns True when this call marked it.
    Expiry and reactivation are audit-logged (metadata only);
    the expiring-soon warning is an alert, not a state change,
    so it is not audited."""
    column = _ACK_ALERT_MARKERS[kind]
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE warning_acknowledgements SET {column} = ?"
            f" WHERE id = ? AND {column} IS NULL",
            (now_iso, ack["id"]),
        )
        if cur.rowcount == 0:
            return False
        if kind in ("expired", "reactivated"):
            _audit(
                conn,
                f"warning_acknowledgement_{kind}",
                "Warning acknowledgement "
                + (
                    "expired"
                    if kind == "expired"
                    else "reactivated by a contract change"
                ),
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def guard_notice_pending(db_path, user_id):
    """True while the one-time guard/digest numbers notice is
    still owed to this existing owner."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT guard_notice_pending FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return bool(row and row["guard_notice_pending"])


def dismiss_guard_notice(db_path, user_id):
    """Dismiss the one-time notice; audited, idempotent."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE users SET guard_notice_pending = 0,"
            " guard_notice_dismissed_at = ?"
            " WHERE id = ? AND guard_notice_pending = 1",
            (_utc_now(), user_id),
        )
        if cursor.rowcount:
            _audit(
                conn,
                "guard_numbers_notice_dismissed",
                "Guard numbers notice dismissed",
                user_id,
            )
        return bool(cursor.rowcount)


def set_acknowledgement_materiality(
    db_path, ack_id, dataset_id, user_id, percent, now=None
):
    """Set or clear (percent None or blank) one active numeric
    aggregate acknowledgement's materiality percentage. Owner
    only, audit-logged with the percentage the owner set.
    Returns (True, None) or (False, plain_error)."""
    parsed = None
    if percent is not None and str(percent).strip() != "":
        parsed = _decimal_or_none(percent)
        if (
            parsed is None
            or parsed <= 0
            or parsed > MAX_ACK_MATERIALITY_PERCENT
        ):
            return False, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}, "
                "or blank to clear it."
            )
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        if ack["rule"] not in NUMERIC_AGGREGATE_RULES:
            return False, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
        previous = ack["materiality_percent"]
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET materiality_percent = ? WHERE id = ?",
            (
                _decimal_text(parsed)
                if parsed is not None else None,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_materiality_set",
            "Warning acknowledgement materiality set",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_materiality_percent=previous,
            materiality_percent=(
                _decimal_text(parsed)
                if parsed is not None else None
            ),
        )
        return True, None
