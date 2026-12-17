"""Warning acknowledgements (track EK store split phase 2).

Extracted verbatim from store.py; store re-exports every name here
so existing callers are unchanged. Leaf module: imports dbconn,
engine, timeutil, audit, and the standard library only.
"""

import json
import math
import statistics
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

import audit as _audit_module
import dbconn
import engine
import timeutil

_audit = _audit_module._audit
_add_column_if_missing = dbconn.add_column_if_missing

# Orphan refill slots (no acknowledgement rows left for the rule
# identity) expire after this many days without an update.
REFILL_SLOT_ORPHAN_DAYS = 180


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


_connect = dbconn.connect


def _is_sample_contract(contract):
    return isinstance(contract, dict) and contract.get("sample") is True


def _is_sample_contract_json(contract_json):
    try:
        return _is_sample_contract(json.loads(contract_json))
    except (TypeError, ValueError):
        return False


def _owned_dataset(conn, dataset_id, user_id):
    return conn.execute(
        "SELECT id, user_id, name, contract_json, workspace_id,"
        " current_contract_version_id, pattern_blocked, ack_aggregate_cap,"
        " ack_aggregate_deviation_cap, archived_at"
        " FROM datasets"
        " WHERE id = ? AND user_id = ?",
        (dataset_id, user_id),
    ).fetchone()



# --- Warning acknowledgements -------------------------------------------
#
# The owner can acknowledge a warning group (column, rule, and
# optionally one exact value) so a known, accepted warning stops
# nagging: acknowledged warnings stay listed on run and share pages,
# marked acknowledged, but weigh zero in the score and stay out of
# the warnings count that drives badges, digest totals, and warning
# alerts. Every exclusion is disclosed with its own count.
#
# An acknowledgement is bound to the contract version it was made
# under: any contract change reactivates the warning, whatever the
# scope. Scopes: "next_delivery" applies to the next delivery
# (manual/API/URL run) and is then consumed; "days_30" expires
# after 30 days; "until_contract_change" lasts until the contract
# changes or the owner revokes it. Audit metadata carries ids,
# scope, and booleans only, never the value or the note.

ACK_SCOPES = ("next_delivery", "days_30", "until_contract_change")
MAX_ACTIVE_ACKNOWLEDGEMENTS = 100
MAX_ACK_NOTE = 500
# Growth guard: an acknowledgement covers the volume it was made
# for, not unbounded growth. The ceiling is the greater of twice
# the observed count or the observed count plus ten; warnings past
# the ceiling in one delivery count as unacknowledged for that run.
ACK_GROWTH_MULTIPLIER = 2
ACK_GROWTH_HEADROOM = 10
MAX_ACK_CEILING = 1_000_000
# Expiry alerts: warn this many days before expiry, and only alert
# on expiry or contract-change reactivation observed within this
# window, so pre-existing acknowledgements never flood on deploy.
ACK_EXPIRY_WARNING_DAYS = 3
ACK_ALERT_RECENT_DAYS = 7
# Near-ceiling indicator: flag an acknowledgement when the latest
# delivery matched at least this share of its ceiling, so the
# owner can raise it before growth starts counting again.
ACK_NEAR_CEILING_SHARE = 0.8
# Aggregate cap: per-group ceilings multiply, so total
# acknowledged warnings in one delivery are also capped per
# dataset. The owner can set the cap; unset, it derives from the
# active acknowledgements: the total volume the owner reviewed
# across active
# acknowledgements plus growth headroom (ten, or a quarter of
# the reviewed volume when that is larger, so a large book is
# not held to a flat ten). One acknowledgement
# therefore keeps its own ceiling, while many acknowledgements
# together cover about the reviewed volume, not the sum of every
# ceiling. Acknowledgements made before the growth guard carry
# no ceiling or observed volume; a dataset with only those has
# no derived cap until the owner sets one.
MAX_ACK_AGGREGATE_CAP = 100_000_000
# Deviation bound: acknowledging a numeric aggregate warning
# (sum, balance, total band, group sum) records how far the
# total sat from expected. A later delivery whose deviation
# exceeds the greater of twice the observed deviation or the
# observed deviation plus one unit is not acknowledged for
# that rule: a cent accepted is not a fortune accepted, and a
# shortfall accepted is not a surplus accepted either, so a
# sign flip counts again. A
# failure with no numeric deviation (blank or disagreeing
# total column, missing group) records an observed deviation
# of zero, so a later numeric deviation over one unit, or a
# later no-deviation failure under a numeric acknowledgement,
# resurfaces instead of hiding under a different failure mode.
ACK_DEVIATION_MULTIPLIER = 2
ACK_DEVIATION_FLOOR = Decimal("1")
MAX_ACK_DEVIATION_BOUND = Decimal("1000000000000000")
NUMERIC_AGGREGATE_RULES = frozenset((
    "sum_equals", "balance", "total_band", "group_sum_equals",
))
# Materiality: an owner-set percentage of the expected total as
# an alternative deviation bound; whichever bound is larger
# applies, so a bound set when totals were small does not
# strangle a book that legitimately grew, and the percentage
# never loosens below the recorded bound.
MAX_ACK_MATERIALITY_PERCENT = Decimal("1000")
# Legacy backfill: acknowledgements made before the growth and
# deviation guards keep no ceiling or bound until the next
# delivery after this ships, which records the observed volume
# and deviation and applies the standard guards from then on,
# with an owner alert and audit entry. The owner can set
# explicit values before that delivery instead. The delivery
# that backfills is judged under the old unlimited terms; the
# guard never tightens silently or retroactively.
# Matched-volume history kept per acknowledgement; the dataset
# page shows the last five deliveries as plain numbers.
ACK_MATCHED_HISTORY_KEEP = 50
ACK_MATCHED_TREND_SHOW = 5
ACK_SNAPSHOT_HISTORY_SHOW = 20
ACK_SNAPSHOT_HISTORY_KEEP = 200
# Provisional backfill: guards recorded from a delivery stay
# provisional for this many days. The owner can confirm them,
# adjust them to explicit values, or roll back to unlimited;
# silence auto-confirms with an alert, so a limit learned from
# one anomalous file is never the final word without a chance
# to object.
ACK_BACKFILL_PROVISIONAL_DAYS = 14
# Forced review: a legacy acknowledgement on a scheduled-only
# dataset (enabled schedule, no source URL, so only scheduled
# re-checks of the stored file run) never meets a real
# delivery to backfill from. It gets a review deadline this
# many days out, a warning this many days before, and pauses
# at the deadline until the owner sets explicit limits or a
# real delivery backfills it.
ACK_REVIEW_DEADLINE_DAYS = 30
ACK_REVIEW_WARNING_DAYS = 7
# Cadence scaling: a monthly or quarterly dataset must not
# auto-confirm provisional limits, or pause a legacy
# acknowledgement, before a second delivery can prove them.
# Both windows scale to twice the median delivery interval
# plus three days, floored at the fixed windows above and
# capped so silence still resolves in bounded time.
ACK_PROVISIONAL_MAX_DAYS = 120
ACK_REVIEW_MAX_DAYS = 180
ACK_CADENCE_HEADROOM_DAYS = 3
MAX_EXPECTED_INTERVAL_DAYS = 365


def ack_window_days(interval_days, floor_days, cap_days):
    """Review window for a delivery interval in days (float or
    None): max(floor, ceil(2 * interval + 3)), capped."""
    if interval_days is None:
        return floor_days
    scaled = math.ceil(
        2 * interval_days + ACK_CADENCE_HEADROOM_DAYS
    )
    return min(cap_days, max(floor_days, scaled))


def dataset_delivery_interval_days(db_path, dataset_id):
    """Median gap in days between real deliveries, or the
    owner-stated expected interval when history is too thin
    (fewer than two deliveries). Returns (days_or_None,
    basis) where basis is "history", "setting", or None.
    Scheduled re-checks never count as deliveries."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT created_at FROM runs"
            " WHERE dataset_id = ?"
            " AND source IN ('manual', 'api', 'url')"
            " AND total_rows > 0"
            " ORDER BY created_at DESC, id DESC LIMIT 60",
            (dataset_id,),
        ).fetchall()
        setting = conn.execute(
            "SELECT expected_interval_days FROM dataset_settings"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
    stamps = []
    for row in rows:
        try:
            stamps.append(datetime.fromisoformat(row[0]))
        except (TypeError, ValueError):
            continue
    # One delivery day counts once: a correction burst on one
    # day, or several uploads in a day, must not collapse the
    # measured interval toward zero.
    days = sorted({stamp.date() for stamp in stamps})[-30:]
    gaps = [
        (later - earlier).days
        for earlier, later in zip(days, days[1:])
        if later > earlier
    ]
    if gaps:
        return statistics.median(gaps), "history"
    if setting is not None and setting[0]:
        return float(setting[0]), "setting"
    return None, None


def ack_cadence_windows(db_path, dataset_id):
    """Provisional and forced-review window lengths in days
    for a dataset, with the interval they came from, for
    disclosure on the dataset page."""
    interval, basis = dataset_delivery_interval_days(
        db_path, dataset_id
    )
    provisional = ack_window_days(
        interval,
        ACK_BACKFILL_PROVISIONAL_DAYS,
        ACK_PROVISIONAL_MAX_DAYS,
    )
    review = ack_window_days(
        interval,
        ACK_REVIEW_DEADLINE_DAYS,
        ACK_REVIEW_MAX_DAYS,
    )
    return {
        "interval_days": interval,
        "basis": basis,
        "provisional_days": provisional,
        "review_days": review,
        "provisional_capped": (
            provisional >= ACK_PROVISIONAL_MAX_DAYS
        ),
        "review_capped": review >= ACK_REVIEW_MAX_DAYS,
        "floored": (
            provisional <= ACK_BACKFILL_PROVISIONAL_DAYS
            and review <= ACK_REVIEW_DEADLINE_DAYS
        ),
    }


def cadence_basis_snapshot(windows, kind, now=None):
    """JSON-able snapshot of the cadence basis behind one
    operative date. kind is "provisional" or "review".
    basis is "history" (median delivery interval), "setting"
    (owner-stated expected interval), or "thin" (history too
    thin, floor window). capped/floored say whether the cap
    or floor, rather than cadence, set the window."""
    window = windows[f"{kind}_days"]
    floor = (
        ACK_BACKFILL_PROVISIONAL_DAYS
        if kind == "provisional"
        else ACK_REVIEW_DEADLINE_DAYS
    )
    cap = (
        ACK_PROVISIONAL_MAX_DAYS
        if kind == "provisional"
        else ACK_REVIEW_MAX_DAYS
    )
    interval = windows.get("interval_days")
    return {
        "basis": windows.get("basis") or "thin",
        "interval_days": interval,
        "window_days": window,
        "capped": bool(interval is not None and window >= cap),
        "floored": bool(window <= floor),
        "set_at": (now or timeutil.utc_now()).isoformat(),
    }


def _parse_cadence_basis(raw):
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def ack_near_ceiling(ack):
    ceiling = ack.get("ceiling")
    matched = ack.get("last_matched_count")
    return bool(
        ceiling
        and matched is not None
        and matched >= ACK_NEAR_CEILING_SHARE * ceiling
    )


def ack_ceiling_for(observed_count):
    return max(
        ACK_GROWTH_MULTIPLIER * observed_count,
        observed_count + ACK_GROWTH_HEADROOM,
    )


def _decimal_or_none(value):
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _decimal_text(number):
    if not number:
        return "0"
    return format(number.normalize(), "f")


def ack_deviation_bound_for(observed_deviation):
    return max(
        ACK_DEVIATION_MULTIPLIER * observed_deviation,
        observed_deviation + ACK_DEVIATION_FLOOR,
    )


def _parse_deviation_bounds_by_group(raw):
    """{group: (observed Decimal, bound Decimal)} from stored
    JSON, or {} when absent or unreadable. Unreadable storage
    falls back to the whole-rule bound, never to no bound."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for group, entry in data.items():
        if not isinstance(entry, dict):
            continue
        observed = _decimal_or_none(entry.get("observed"))
        bound = _decimal_or_none(entry.get("bound"))
        if observed is not None and bound is not None:
            result[str(group)] = (observed, bound)
    return result


def _deviation_bounds_by_group_text(bounds):
    return json.dumps({
        group: {
            "observed": _decimal_text(observed),
            "bound": _decimal_text(bound),
        }
        for group, (observed, bound) in sorted(bounds.items())
    })


def ack_aggregate_cap_for(owner_cap, acknowledgements):
    """Effective dataset aggregate cap for one delivery.

    An owner-set cap wins and bounds every acknowledgement,
    legacy ones included. Unset, the cap derives from the
    acknowledgements in force (see MAX_ACK_AGGREGATE_CAP note):
    total observed volume plus headroom (ten, or a quarter of
    the reviewed volume), so one large ceiling cannot fund
    growth in other acknowledgements. A single acknowledgement
    keeps its own ceiling. None means no aggregate cap
    applies, which happens when no acknowledgement is in force
    or any in force predates the growth guard: a derived cap
    never silently bounds a legacy acknowledgement that was
    promised unlimited, so bounding a mixed set is the owner's
    explicit cap.
    """
    if owner_cap is not None:
        return owner_cap
    if not acknowledgements:
        return None
    if any(
        ack.get("ceiling") is None
        or ack.get("observed_count") is None
        for ack in acknowledgements
    ):
        return None
    reviewed = sum(
        ack["observed_count"] for ack in acknowledgements
    )
    headroom = max(ACK_GROWTH_HEADROOM, reviewed // 4)
    derived = reviewed + headroom
    if len(acknowledgements) == 1:
        derived = max(derived, acknowledgements[0]["ceiling"])
    return derived


def ack_is_legacy(ack):
    """True while an acknowledgement still lacks a guard it
    should carry: no ceiling or observed volume, or a numeric
    aggregate rule with no deviation bound. A rolled-back
    acknowledgement is legacy by the owner's explicit choice
    and is excluded by callers that would re-record guards."""
    return (
        ack.get("ceiling") is None
        or ack.get("observed_count") is None
        or (
            ack.get("rule") in NUMERIC_AGGREGATE_RULES
            and ack.get("deviation_bound") is None
        )
    )


def ack_review_paused(ack, now_iso):
    """True when a forced-review deadline has passed and the
    acknowledgement is still legacy: it pauses on scheduled
    re-checks until explicit limits or a real delivery."""
    deadline = ack.get("review_deadline_at")
    return bool(
        deadline
        and deadline <= now_iso
        and ack_is_legacy(ack)
    )


def ack_aggregate_deviation_cap_for(owner_cap, acknowledgements):
    """Effective dataset cap on total acknowledged absolute
    deviation in one delivery, as a Decimal or None.

    An owner-set cap wins and bounds every numeric aggregate
    acknowledgement, legacy ones included. Unset, the cap
    derives from the deviation bounds in force: four fifths
    of their total across several acknowledgements, so the
    total budget is below the sum of individual maxima and
    the cap can actually bind when every acknowledgement is
    near its bound at once. A
    whole-rule group-sum acknowledgement contributes the sum
    of its per-group bounds. One acknowledgement keeps its own
    bound. None means no cap applies: no numeric aggregate
    acknowledgement is in force, or one predates the deviation
    guard, so a derived cap never silently bounds a legacy
    acknowledgement promised unlimited.
    """
    parsed_owner = _decimal_or_none(owner_cap)
    if parsed_owner is not None:
        return parsed_owner
    numeric = [
        ack for ack in acknowledgements
        if ack.get("rule") in NUMERIC_AGGREGATE_RULES
    ]
    if not numeric:
        return None
    if any(
        _decimal_or_none(ack.get("deviation_bound")) is None
        for ack in numeric
    ):
        return None
    if any(
        _decimal_or_none(ack.get("materiality_percent"))
        is not None
        for ack in numeric
    ):
        # A materiality percentage widens a bound by the
        # expected total, which varies per delivery, so no
        # fixed derived cap can honor it; bounding that set
        # takes an owner-set cap.
        return None
    total = Decimal(0)
    for ack in numeric:
        per_group = _parse_deviation_bounds_by_group(
            ack.get("deviation_bounds_by_group")
        )
        if per_group:
            total += sum(
                (bound for _observed, bound in per_group.values()),
                Decimal(0),
            )
        else:
            total += _decimal_or_none(ack["deviation_bound"])
    if len(numeric) == 1:
        # One acknowledgement keeps its own bound (or the sum
        # of its per-group bounds); the aggregate budget only
        # shares across several acknowledgements.
        return total
    with localcontext() as context:
        context.prec = 60
        return total * Decimal(4) / Decimal(5)
_ACK_RULE_TO_SEVERITY_KIND = {
    "required": "required",
    "type": "type",
    "range": "range",
    "pattern": "pattern",
    "allowed": "allowed",
    "unique": "unique",
    "missing_column": "missing",
}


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


def _ack_status(row, current_version_id, now_iso):
    if row["revoked_at"]:
        return "revoked"
    if row["consumed_at"]:
        return "used"
    if row["contract_version_id"] != current_version_id:
        return "contract changed"
    if row["expires_at"] and row["expires_at"] <= now_iso:
        return "expired"
    return "active"


def _ack_is_active(row, current_version_id, now_iso):
    return _ack_status(row, current_version_id, now_iso) == "active"


def _cross_rule_attributed_columns(rule):
    """Columns a rule's violations can be attributed to. Whole-file
    row-count rules attribute to no column (stored as empty). A
    sum-to-total-column rule attributes its blank/disagreeing total
    violations to the total column, the rest to the summed column."""
    kind = rule.get("kind")
    if kind == "date_order":
        return {rule.get("right")}
    if kind == "compare":
        return {rule.get("left")}
    if kind == "product":
        return {rule.get("result")}
    if kind in ("required_if", "total_band"):
        return {rule.get("column")}
    if kind == "balance":
        return {rule.get("left")}
    if kind == "group_count_band":
        return {rule.get("group_by")}
    if kind == "group_unique":
        # Row repeats attribute to the value column; missing or
        # unlisted expected groups attribute to the group column.
        return {rule.get("column"), rule.get("group_by")}
    if kind in ("sum_equals", "group_sum_equals"):
        columns = {rule.get("column")}
        if rule.get("expected_column"):
            columns.add(rule["expected_column"])
        if kind == "group_sum_equals":
            columns.add(rule.get("group_by"))
        return columns
    if kind == "row_count_band":
        return {""}
    return set()


def _warning_group_is_acknowledgeable(contract, column_name, rule):
    """True when (column, rule) can produce warnings under the
    current contract: a column rule whose effective severity is
    warning, or a warning cross-field rule attributed to the column.
    Errors cannot be acknowledged; fix the contract or the file."""
    if rule in engine.CROSS_RULE_KINDS:
        return any(
            isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and column_name in _cross_rule_attributed_columns(cross)
            for cross in contract.get("cross_rules") or []
        )
    kind = _ACK_RULE_TO_SEVERITY_KIND.get(rule)
    if kind is None:
        return False
    for column in contract.get("columns", []):
        if isinstance(column, dict) and column.get("name") == column_name:
            return engine.column_rule_severity(column, kind) == "warning"
    return False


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
    if scope not in ACK_SCOPES:
        return None, "Pick how long the acknowledgement lasts."
    if not isinstance(column_name, str) or (
        not column_name and rule != "row_count_band"
    ):
        return None, "That warning group is not in the current contract."
    if value is not None and (
        not isinstance(value, str) or len(value) > 1000
    ):
        return None, "That warning value cannot be acknowledged."
    if group is not None and (
        not isinstance(group, str) or not group or len(group) > 1000
    ):
        return None, "That warning group cannot be acknowledged."
    if group is not None and rule not in engine.GROUP_KINDS:
        return None, (
            "Only grouped rules can be acknowledged for one "
            "group; this rule is acknowledged as a whole."
        )
    note = (note or "").strip() or None
    if note is not None and len(note) > MAX_ACK_NOTE:
        return None, f"Notes can have up to {MAX_ACK_NOTE} characters."
    materiality = None
    if materiality_percent is not None and str(
        materiality_percent
    ).strip() != "":
        materiality = _decimal_or_none(materiality_percent)
        if (
            materiality is None
            or materiality <= 0
            or materiality > MAX_ACK_MATERIALITY_PERCENT
        ):
            return None, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}."
            )
        if rule not in NUMERIC_AGGREGATE_RULES:
            return None, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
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
        if group is not None:
            acknowledgeable = any(
                isinstance(cross, dict)
                and cross.get("kind") == rule
                and cross.get("severity") == "warning"
                and cross.get("group_by") == column_name
                for cross in contract.get("cross_rules") or []
            )
        else:
            acknowledgeable = _warning_group_is_acknowledgeable(
                contract, column_name, rule
            )
        if not acknowledgeable:
            return None, (
                "Only warnings can be acknowledged. That column and "
                "rule do not produce warnings under the current "
                "contract."
            )
        if rule in engine.CROSS_RULE_KINDS:
            # Bind to one rule instance. The dataset page passes
            # the fingerprint of the rule that fired; without one,
            # derive it when exactly one warning rule matches, and
            # refuse to guess between distinct rules.
            candidates = [
                cross for cross in contract.get("cross_rules") or []
                if isinstance(cross, dict)
                and cross.get("kind") == rule
                and cross.get("severity") == "warning"
                and (
                    cross.get("group_by") == column_name
                    if group is not None
                    else column_name
                    in _cross_rule_attributed_columns(cross)
                )
            ]
            fingerprints = {
                engine.cross_rule_fingerprint(cross)
                for cross in candidates
            }
            if rule_fingerprint is not None:
                if rule_fingerprint not in fingerprints:
                    return None, (
                        "That warning rule is not in the current "
                        "contract."
                    )
            elif len(fingerprints) == 1:
                rule_fingerprint = fingerprints.pop()
            elif len(fingerprints) > 1:
                return None, (
                    "More than one rule matches that warning; "
                    "acknowledge it from the latest run list so "
                    "the exact rule is recorded."
                )
        if rule in engine.CROSS_RULE_KINDS and value is not None:
            # A cross-field failure is a combination of columns; the
            # attributed column value alone does not identify it, so
            # cross-field acknowledgements cover the whole rule, or
            # one named group for grouped rules.
            return None, (
                "Cross-field warnings are acknowledged for the whole "
                "rule, or one group for grouped rules, not one "
                "value."
            )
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
            return None, (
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
            return None, (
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
        # Deviation bound for numeric aggregate rules: the largest
        # deviation on the reviewed run, or zero when the failure
        # carried no numeric distance. The retained list is
        # capped, but aggregate rules fire once per rule or group,
        # so their deviations are never crowded out by row volume
        # in practice; a truncated list understates at worst and
        # the bound headroom plus raise control cover it.
        observed_deviation = None
        deviation_bound = None
        deviation_bounds_by_group = None
        if rule in NUMERIC_AGGREGATE_RULES:
            if group is not None:
                deviation_rows = conn.execute(
                    "SELECT deviation, group_value FROM violations"
                    " WHERE run_id = ? AND rule = ?"
                    " AND severity = 'warning'"
                    " AND group_by = ? AND group_value = ?"
                    " AND (? IS NULL OR rule_fingerprint = ?)"
                    " AND deviation IS NOT NULL",
                    (
                        latest["id"], rule, column_name, group,
                        rule_fingerprint, rule_fingerprint,
                    ),
                ).fetchall()
            else:
                deviation_rows = conn.execute(
                    "SELECT deviation, group_value FROM violations"
                    " WHERE run_id = ?"
                    " AND (column_name = ?"
                    "      OR (? = '' AND column_name IS NULL))"
                    " AND rule = ? AND severity = 'warning'"
                    " AND (? IS NULL OR rule_fingerprint = ?)",
                    (
                        latest["id"], column_name, column_name, rule,
                        rule_fingerprint, rule_fingerprint,
                    ),
                ).fetchall()
            deviations = [
                number for number in (
                    _decimal_or_none(row["deviation"])
                    for row in deviation_rows
                ) if number is not None
            ]
            observed_deviation = max(
                deviations, key=abs, default=Decimal(0)
            )
            deviation_bound = ack_deviation_bound_for(
                abs(observed_deviation)
            )
            if group is None and rule == "group_sum_equals":
                # Group failures attribute to different columns
                # (summed, subtotal, group-by), so read every
                # warning this rule fired on the reviewed run.
                deviation_rows = conn.execute(
                    "SELECT deviation, group_value FROM violations"
                    " WHERE run_id = ? AND rule = ?"
                    " AND severity = 'warning'"
                    " AND (? IS NULL OR rule_fingerprint = ?)",
                    (
                        latest["id"], rule,
                        rule_fingerprint, rule_fingerprint,
                    ),
                ).fetchall()
                deviations = [
                    number for number in (
                        _decimal_or_none(row["deviation"])
                        for row in deviation_rows
                    ) if number is not None
                ]
                observed_deviation = max(
                    deviations, key=abs, default=Decimal(0)
                )
                deviation_bound = ack_deviation_bound_for(
                    abs(observed_deviation)
                )
                # Per-group bounds: each observed group keeps its
                # own accepted deviation. A group that only
                # failed without a numeric deviation records
                # zero, like the whole-rule case. Groups never
                # observed get the floor bound only at match
                # time, so one group's fortune never funds
                # another group's.
                per_group = {}
                for dev_row in deviation_rows:
                    name = dev_row["group_value"]
                    if name is None:
                        continue
                    number = _decimal_or_none(
                        dev_row["deviation"]
                    )
                    current = per_group.get(name)
                    if current is None or (
                        number is not None
                        and abs(number) > abs(current)
                    ):
                        per_group[name] = (
                            number if number is not None
                            else Decimal(0)
                        )
                deviation_bounds_by_group = {
                    name: (
                        observed,
                        ack_deviation_bound_for(abs(observed)),
                    )
                    for name, observed in per_group.items()
                }
        existing = conn.execute(
            "SELECT * FROM warning_acknowledgements WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
        active = [
            ack for ack in existing
            if _ack_is_active(
                ack, row["current_contract_version_id"], now_iso
            )
        ]
        if len(active) >= MAX_ACTIVE_ACKNOWLEDGEMENTS:
            return None, (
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
                    return None, (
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
                    return None, (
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
                return None, "That warning is already acknowledged."
            if ack["value"] is None or value is None:
                return None, (
                    "An overlapping acknowledgement already covers "
                    "part of that warning group. Revoke it first."
                )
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


def _record_snapshot_history(
    conn, ack_id, kind, event, basis, operative_date, now_iso
):
    """Append one cadence snapshot history row. Basis may be a
    dict, JSON text, or None (a clear with no snapshot left).
    Counts and dates only: the basis snapshot itself carries
    no acknowledged values or group names, and nothing else
    is stored here."""
    parsed = _parse_cadence_basis(basis)
    # Strict allowlist: future basis fields must not leak
    # into retained history or exports without review.
    basis_dict = (
        {
            key: parsed[key]
            for key in (
                "basis", "interval_days", "window_days",
                "capped", "floored", "set_at",
            )
            if key in parsed
        }
        if parsed else None
    )
    conn.execute(
        "INSERT INTO ack_snapshot_history"
        " (acknowledgement_id, kind, event, basis_json,"
        "  window_days, operative_date, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ack_id,
            kind,
            event,
            json.dumps(basis_dict) if basis_dict else None,
            basis_dict.get("window_days") if basis_dict else None,
            operative_date,
            now_iso,
        ),
    )
    # Bounded retention: newest rows per acknowledgement, so
    # acknowledgement churn cannot grow history without
    # limit. The dataset page states when older rows were
    # pruned via the total it cannot show.
    conn.execute(
        "DELETE FROM ack_snapshot_history"
        " WHERE acknowledgement_id = ? AND id NOT IN"
        " (SELECT id FROM ack_snapshot_history"
        "  WHERE acknowledgement_id = ?"
        "  ORDER BY id DESC LIMIT ?)",
        (ack_id, ack_id, ACK_SNAPSHOT_HISTORY_KEEP),
    )


def list_warning_acknowledgements(db_path, dataset_id, user_id, now=None):
    """Newest first, each with a plain status word, or None when the
    user does not own the dataset."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? ORDER BY id DESC LIMIT 100",
            (dataset_id,),
        ).fetchall()
    trend = {}
    if rows:
        with _connect(db_path) as conn:
            history = conn.execute(
                "SELECT acknowledgement_id, matched_count"
                " FROM ack_matched_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history:
            bucket = trend.setdefault(item["acknowledgement_id"], [])
            if len(bucket) < ACK_MATCHED_TREND_SHOW:
                bucket.append(item["matched_count"])
    snapshot_history = {}
    snapshot_history_total = {}
    if rows:
        with _connect(db_path) as conn:
            history_rows = conn.execute(
                "SELECT acknowledgement_id, kind, event,"
                " basis_json, window_days, operative_date,"
                " created_at FROM ack_snapshot_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history_rows:
            snapshot_history_total[item["acknowledgement_id"]] = (
                snapshot_history_total.get(
                    item["acknowledgement_id"], 0
                ) + 1
            )
            bucket = snapshot_history.setdefault(
                item["acknowledgement_id"], []
            )
            if len(bucket) < ACK_SNAPSHOT_HISTORY_SHOW:
                bucket.append({
                    "kind": item["kind"],
                    "event": item["event"],
                    "basis": _parse_cadence_basis(
                        item["basis_json"]
                    ),
                    "window_days": item["window_days"],
                    "operative_date": item["operative_date"],
                    "created_at": item["created_at"],
                })
    result = []
    for ack in rows:
        entry = dict(ack)
        entry["status"] = _ack_status(
            ack, row["current_contract_version_id"], now_iso
        )
        entry["active"] = entry["status"] == "active"
        entry["near_ceiling"] = bool(
            entry["active"] and ack_near_ceiling(entry)
        )
        entry["provisional"] = bool(
            entry["active"]
            and entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        entry["review_paused"] = bool(
            entry["active"]
            and ack_review_paused(entry, now_iso)
        )
        entry["legacy"] = ack_is_legacy(entry)
        entry["provisional_basis"] = _parse_cadence_basis(
            entry.get("provisional_basis")
        )
        entry["review_basis"] = _parse_cadence_basis(
            entry.get("review_basis")
        )
        # Last deliveries matched volume, oldest first, as plain
        # numbers. Acknowledgements from before the history fall
        # back to their latest matched count alone.
        matched_trend = list(reversed(trend.get(entry["id"], [])))
        if not matched_trend and entry.get("last_matched_count") is not None:
            matched_trend = [entry["last_matched_count"]]
        entry["matched_trend"] = matched_trend
        entry["snapshot_history"] = snapshot_history.get(
            entry["id"], []
        )
        entry["snapshot_history_total"] = (
            snapshot_history_total.get(entry["id"], 0)
        )
        result.append(entry)
    return result


def revoke_warning_acknowledgement(db_path, ack_id, dataset_id, user_id):
    """Owner only. Returns True when an active acknowledgement was
    revoked; the warning counts again from the next run."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET revoked_at = ?"
            " WHERE id = ? AND dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL",
            (_utc_now(), ack_id, dataset_id),
        )
        if cur.rowcount == 0:
            return False
        _audit(
            conn,
            "warning_acknowledgement_revoked",
            "Warning acknowledgement revoked",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
        )
        return True


def active_warning_acknowledgements(
    db_path, dataset_id, contract_version_id, now=None,
    source=None,
):
    """Acknowledgements in force for a run pinned to this contract
    version: not revoked, not consumed, not expired, and made under
    the same contract version (a contract change reactivates).

    A legacy acknowledgement past its forced-review deadline
    pauses: scheduled re-checks no longer apply it, so those
    warnings resurface. A real delivery (manual, API, or URL
    fetch) still applies it under the old unlimited terms and
    backfills the standard guards, which is one of the two
    ways out of the pause; setting explicit limits is the
    other. Provisional backfilled guards are flagged on the
    entry so excess wording can say the limits are
    provisional."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
    result = []
    for row in rows:
        if not _ack_is_active(row, contract_version_id, now_iso):
            continue
        entry = dict(row)
        entry["provisional"] = bool(
            entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        if ack_review_paused(entry, now_iso) and source not in (
            "manual", "api", "url",
        ):
            continue
        result.append(entry)
    return result


def warning_acknowledgement_matcher(
    acknowledgements, aggregate_cap=None,
    aggregate_deviation_cap=None, slot_queue_times=None,
):
    """Engine matcher (column, rule, value, group, group_by) ->
    bool. A value-specific acknowledgement matches only that exact
    value; a value-free one matches every value for the column and
    rule. A per-group acknowledgement matches that named group's
    warnings under the grouped rule however they are attributed,
    and no other group's.

    Growth guard: each acknowledgement covers up to its ceiling of
    matching warnings in one delivery, in the order validation
    reports them. Matches past the ceiling return False, so they
    count as ordinary unacknowledged warnings for that run, and
    are tallied on matcher.excess for disclosure. A NULL ceiling
    (acknowledgements made before the guard) is unlimited. One
    matcher serves one validation; counts never carry across runs.

    Two more guards share the excess tally, each tallied apart so
    disclosure can name the guard that fired. Deviation bound: a
    numeric aggregate acknowledgement covers only deviations up
    to its bound; a larger deviation, or a failure with no
    numeric deviation under a bounded acknowledgement, counts
    again. Aggregate cap: total acknowledged warnings in the
    delivery stop at the dataset cap, so many per-group
    ceilings cannot multiply into unbounded cover. Streaming
    credits in validation order, then finalize() reassigns cap
    credit fairly: each acknowledgement's reviewed volume is
    reserved first and shared headroom is split in proportion
    to growth past reviewed volume, so excess is attributed to
    the acknowledgements that grew, independent of row or rule
    order. Each excess warning carries exactly one reason:
    ceiling, then deviation, then aggregate cap, then the
    aggregate deviation cap, in that precedence.
    Per-acknowledgement reasons land on
    ack_info[id]["excess_reasons"]. The aggregate deviation
    cap bounds total acknowledged absolute deviation across
    numeric aggregate acknowledgements; finalize() demotes
    the largest credited deviations first, so attribution does
    not depend on validation order. Excess from an
    acknowledgement whose backfilled guards are still
    provisional is tallied apart, so alert and run wording can
    say the limits are provisional.

    A whole-rule group-sum acknowledgement with per-group
    bounds judges each group against its own bound; a group
    never observed when the acknowledgement was made gets the
    floor bound only. An owner-set materiality percentage of
    the expected total widens the bound when it is larger.
    Legacy acknowledgements (no ceiling, or a numeric rule
    with no deviation bound) match unlimited on this delivery
    and record what they matched on ack_info, so the caller
    can backfill the standard guards for the next delivery.
    """
    groups = {}
    group_entries = {}
    ack_info = {}
    for ack in acknowledgements:
        # Whole-file acknowledgements store an empty column; their
        # violations carry no column at all.
        column = ack["column_name"] or None
        entry = {
            "id": ack["id"],
            "column": column,
            "rule": ack["rule"],
            "value": ack["value"],
            "group": ack.get("group_value"),
            "group_by": (
                ack["column_name"]
                if ack.get("group_value") is not None else None
            ),
            "rule_fingerprint": ack.get("rule_fingerprint"),
            "ceiling": ack.get("ceiling"),
            "observed_count": ack.get("observed_count"),
            "deviation_bound": ack.get("deviation_bound"),
            "observed_deviation": ack.get("observed_deviation"),
            "deviation_bounds_by_group": (
                _parse_deviation_bounds_by_group(
                    ack.get("deviation_bounds_by_group")
                )
            ),
            "materiality_percent": ack.get(
                "materiality_percent"
            ),
            "legacy": (
                ack.get("ceiling") is None
                or ack.get("observed_count") is None
                or (
                    ack["rule"] in NUMERIC_AGGREGATE_RULES
                    and ack.get("deviation_bound") is None
                )
            ),
            "backfill_deviations": {},
            "provisional": bool(ack.get("provisional")),
            "refill_credited_at": ack.get("last_refill_at") or "",
            "ack_created_at": ack.get("created_at") or "",
            "matched": 0,
            "excess_reasons": {},
            # Every guard that demonstrably fired on an excess
            # warning; excess_reasons keeps the single
            # precedence winner for the counters, guard_reasons
            # discloses the rest so simultaneous violations
            # are not hidden behind the winner.
            "guard_reasons": {},
        }
        if entry["group"] is not None:
            group_entries.setdefault(
                (entry["group_by"], ack["rule"], entry["group"]), []
            ).append(entry)
        else:
            groups.setdefault((column, ack["rule"]), []).append(entry)
        ack_info[ack["id"]] = entry

    credited_keys = {}
    aggregate_excess_keys = {}
    # Absolute deviation per candidate key, for the aggregate
    # deviation cap finalize pass.
    deviation_by_key = {}

    def _excess(entry, reason, key=None, also=()):
        matches.excess += 1
        matches.excess_by_ack[entry["id"]] = (
            matches.excess_by_ack.get(entry["id"], 0) + 1
        )
        reasons = entry["excess_reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
        guards = entry["guard_reasons"]
        for fired in (reason, *also):
            guards[fired] = guards.get(fired, 0) + 1
        if entry.get("provisional"):
            matches.provisional_excess += 1
        if reason == "aggregate_cap":
            matches.aggregate_excess += 1
            if key is not None:
                aggregate_excess_keys.setdefault(
                    entry["id"], []
                ).append(key)
        elif reason == "deviation":
            matches.deviation_excess += 1
        elif reason == "aggregate_deviation_cap":
            matches.aggregate_deviation_excess += 1
        return False

    def matches(
        column, rule, value, group=None, group_by=None,
        rule_fingerprint=None, deviation=None, row=None,
        expected=None,
    ):
        candidates = list(groups.get((column, rule), ()))
        if group is not None:
            candidates += group_entries.get((group_by, rule, group), ())
        for entry in candidates:
            if (
                entry["rule_fingerprint"] is not None
                and entry["rule_fingerprint"] != rule_fingerprint
            ):
                continue
            if entry["value"] is not None and entry["value"] != value:
                continue
            entry["matched"] += 1
            if entry["legacy"]:
                delivered_now = _decimal_or_none(deviation)
                key_group = group
                current = entry["backfill_deviations"].get(
                    key_group
                )
                if current is None or (
                    delivered_now is not None
                    and (
                        current is None
                        or abs(delivered_now) > abs(current)
                    )
                ):
                    entry["backfill_deviations"][key_group] = (
                        delivered_now
                        if delivered_now is not None
                        else Decimal(0)
                    )
            ceiling = entry["ceiling"]
            ceiling_fired = (
                ceiling is not None
                and entry["matched"] > ceiling
            )
            deviation_fired = False
            bound = _decimal_or_none(entry["deviation_bound"])
            observed = _decimal_or_none(
                entry["observed_deviation"]
            )
            per_group = entry["deviation_bounds_by_group"]
            if per_group and group is not None:
                if group in per_group:
                    observed, bound = per_group[group]
                else:
                    # Never observed when acknowledged: the
                    # floor bound only, either direction.
                    observed, bound = Decimal(0), ACK_DEVIATION_FLOOR
            materiality = _decimal_or_none(
                entry["materiality_percent"]
            )
            expected_total = _decimal_or_none(expected)
            if (
                bound is not None
                and materiality is not None
                and expected_total is not None
            ):
                with localcontext() as context:
                    context.prec = 60
                    material = (
                        abs(expected_total) * materiality / 100
                    )
                bound = max(bound, material)
            if bound is not None:
                delivered = _decimal_or_none(deviation)
                sign_flip = (
                    delivered is not None
                    and observed not in (None, Decimal(0))
                    and delivered != 0
                    and (delivered < 0) != (observed < 0)
                )
                # A non-numeric failure (missing group, blank
                # total) under an acknowledgement that reviewed
                # no amount is the same failure mode the owner
                # accepted; under one that reviewed an amount it
                # is a mode change and counts again.
                same_non_numeric = (
                    delivered is None
                    and observed == Decimal(0)
                )
                if not same_non_numeric and (
                    delivered is None
                    or abs(delivered) > bound
                    or sign_flip
                ):
                    deviation_fired = True
            aggregate_full = (
                aggregate_cap is not None
                and matches.acknowledged_total >= aggregate_cap
            )
            if ceiling_fired or deviation_fired:
                also = []
                if ceiling_fired and deviation_fired:
                    also.append("deviation")
                if aggregate_full:
                    also.append("aggregate_cap")
                return _excess(
                    entry,
                    "ceiling" if ceiling_fired else "deviation",
                    also=also,
                )
            key = (column, rule, group, group_by, row)
            delivered_abs = _decimal_or_none(deviation)
            if delivered_abs is not None:
                deviation_by_key.setdefault(key, []).append(
                    (entry["id"], abs(delivered_abs))
                )
            if aggregate_full:
                return _excess(entry, "aggregate_cap", key)
            matches.acknowledged_total += 1
            if (
                aggregate_cap is not None
                or aggregate_deviation_cap is not None
            ):
                credited_keys.setdefault(entry["id"], []).append(
                    key
                )
            return True
        return False

    def finalize():
        """Reassign aggregate-cap credit fairly, then enforce
        the aggregate deviation cap; return (demoted_keys,
        promoted_keys) for the engine counts. Idempotent: a
        second call moves nothing."""
        if matches._finalized:
            return [], []
        if aggregate_cap is None and (
            aggregate_deviation_cap is None
        ):
            return [], []
        matches._finalized = True
        demoted = []
        promoted = []
        promoted_counts = {}

        def tally(ack_id, reason, delta):
            entry = ack_info[ack_id]
            reasons = entry["excess_reasons"]
            reasons[reason] = reasons.get(reason, 0) + delta
            if not reasons[reason]:
                del reasons[reason]
            guards = entry["guard_reasons"]
            guards[reason] = guards.get(reason, 0) + delta
            if not guards[reason]:
                del guards[reason]
            matches.excess += delta
            if reason == "aggregate_cap":
                matches.aggregate_excess += delta
            elif reason == "aggregate_deviation_cap":
                matches.aggregate_deviation_excess += delta
            if entry.get("provisional"):
                matches.provisional_excess += delta
            matches.excess_by_ack[ack_id] = (
                matches.excess_by_ack.get(ack_id, 0) + delta
            )
            if not matches.excess_by_ack[ack_id]:
                del matches.excess_by_ack[ack_id]

        if aggregate_cap is not None:
            candidates = {}
            for ack_id in ack_info:
                credited = len(credited_keys.get(ack_id, ()))
                excess = len(
                    aggregate_excess_keys.get(ack_id, ())
                )
                if credited or excess:
                    candidates[ack_id] = credited + excess
            if sum(candidates.values()) > aggregate_cap:
                reserves = {}
                for ack_id, total in candidates.items():
                    observed = ack_info[ack_id]["observed_count"]
                    reserves[ack_id] = (
                        total if observed is None
                        else min(total, observed)
                    )

                def split(amount, weights):
                    total_weight = sum(weights.values())
                    if amount <= 0 or total_weight <= 0:
                        return {ack_id: 0 for ack_id in weights}
                    shares = {}
                    remainders = []
                    for ack_id, weight in weights.items():
                        exact = amount * weight
                        shares[ack_id] = exact // total_weight
                        remainders.append(
                            (exact % total_weight, ack_id)
                        )
                    leftover = amount - sum(shares.values())
                    for _remainder, ack_id in sorted(
                        remainders, reverse=True
                    )[:leftover]:
                        shares[ack_id] += 1
                    return shares

                if sum(reserves.values()) <= aggregate_cap:
                    growth = {
                        ack_id: (
                            candidates[ack_id]
                            - reserves[ack_id]
                        )
                        for ack_id in candidates
                    }
                    extra = split(
                        aggregate_cap
                        - sum(reserves.values()),
                        growth,
                    )
                    quotas = {
                        ack_id: (
                            reserves[ack_id] + extra[ack_id]
                        )
                        for ack_id in candidates
                    }
                else:
                    quotas = split(aggregate_cap, reserves)
                for ack_id, quota in quotas.items():
                    credited = credited_keys.get(ack_id, [])
                    excess_keys = aggregate_excess_keys.get(
                        ack_id, []
                    )
                    if len(credited) > quota:
                        move = credited[quota:]
                        demoted.extend(move)
                        tally(
                            ack_id, "aggregate_cap", len(move)
                        )
                    elif quota > len(credited):
                        move = excess_keys[
                            : quota - len(credited)
                        ]
                        promoted.extend(move)
                        promoted_counts[ack_id] = len(move)
                        tally(
                            ack_id, "aggregate_cap", -len(move)
                        )

        if aggregate_deviation_cap is not None:
            # Credited numeric warnings after the count-cap
            # pass, with the deviation each carries. Demote
            # the largest absolute deviations first until the
            # total fits, so the biggest accepted deviation
            # resurfaces before smaller ones and attribution
            # never depends on validation order.
            demoted_counts = {}
            for key in demoted:
                demoted_counts[key] = (
                    demoted_counts.get(key, 0) + 1
                )
            remaining_deviations = {
                key: list(entries)
                for key, entries in deviation_by_key.items()
            }

            def take_deviation(key, ack_id=None):
                entries = remaining_deviations.get(key, [])
                for index, (owner, amount) in enumerate(
                    entries
                ):
                    if ack_id is None or owner == ack_id:
                        del entries[index]
                        return owner, amount
                return None

            credited_deviations = []
            for ack_id, keys in credited_keys.items():
                for key in keys:
                    if demoted_counts.get(key):
                        demoted_counts[key] -= 1
                        take_deviation(key, ack_id)
                        continue
                    taken = take_deviation(key, ack_id)
                    if taken is not None:
                        credited_deviations.append(
                            (key, ack_id, taken[1])
                        )
            for key in promoted:
                taken = take_deviation(key)
                if taken is not None:
                    credited_deviations.append(
                        (key, taken[0], taken[1])
                    )
            total = sum(
                (amount for _k, _a, amount
                 in credited_deviations),
                Decimal(0),
            )
            if total > aggregate_deviation_cap:
                credited_deviations.sort(
                    key=lambda item: (
                        -item[2], str(item[0]), item[1]
                    )
                )
                for key, ack_id, amount in credited_deviations:
                    if total <= aggregate_deviation_cap:
                        break
                    total -= amount
                    if key in promoted:
                        # Promoted by the count cap, demoted
                        # by deviation: net no engine move,
                        # one excess warning under the
                        # deviation reason. The aggregate cap
                        # also fired on it while streaming, so
                        # disclose both guards.
                        promoted.remove(key)
                        guards = ack_info[ack_id][
                            "guard_reasons"
                        ]
                        guards["aggregate_cap"] = (
                            guards.get("aggregate_cap", 0) + 1
                        )
                    else:
                        demoted.append(key)
                    tally(
                        ack_id,
                        "aggregate_deviation_cap",
                        1,
                    )
            # Refill: deviation demotion frees count-cap
            # headroom, so the next aggregate-excess warnings
            # take the freed credit instead of the cap going
            # unused. Priority rotates to the least recently
            # refill-credited rule identity: acknowledgements
            # sharing a column and rule kind share one queue
            # slot, so splitting one acknowledgement into
            # several cannot multiply its turns. A slot's
            # queue time is the latest credit-or-creation time
            # among its members, so a fresh split joins the
            # back of the queue instead of jumping ahead, and
            # crediting any member credits the slot (the
            # stamp lands on every member). Acknowledgement
            # id breaks ties, then validation order within
            # one acknowledgement. A candidate whose
            # deviation would break the deviation cap is
            # skipped and that guard is disclosed for it.
            if aggregate_cap is not None:
                credited_final = (
                    matches.acknowledged_total
                    - len(demoted) + len(promoted)
                )
                headroom = aggregate_cap - credited_final
                if headroom > 0:
                    # Sleeper floor: a never-credited
                    # acknowledgement queues by creation time,
                    # but not ahead of the current credit
                    # cycle, so an old sleeper cannot jump
                    # past everyone credited since it was made.
                    credited_stamps = [
                        info["refill_credited_at"]
                        for info in ack_info.values()
                        if info.get("refill_credited_at")
                    ]
                    sleeper_floor = (
                        min(credited_stamps)
                        if credited_stamps else ""
                    )
                    slot_times = {}
                    for info in ack_info.values():
                        slot = (info["column"], info["rule"])
                        stamp = (
                            info.get("refill_credited_at")
                            or max(
                                info.get("ack_created_at") or "",
                                sleeper_floor,
                            )
                        )
                        if stamp > slot_times.get(slot, ""):
                            slot_times[slot] = stamp
                    # Persisted slot clock: monotonic across
                    # member removal and reactivation.
                    for slot, stamp in (
                        slot_queue_times or {}
                    ).items():
                        if stamp > slot_times.get(slot, ""):
                            slot_times[slot] = stamp

                    slot_credited = {}
                    for info in ack_info.values():
                        slot = (info["column"], info["rule"])
                        if info.get("refill_credited_at"):
                            slot_credited[slot] = True
                    for slot in (slot_queue_times or {}):
                        slot_credited[slot] = True

                    def refill_priority(ack_id):
                        info = ack_info[ack_id]
                        slot = (info["column"], info["rule"])
                        return (
                            slot_times.get(slot, ""),
                            # At equal queue time a slot that
                            # has never taken credit goes
                            # before one credited at that
                            # moment: the sleeper floor caps
                            # aging at the cycle start, it
                            # does not erase the wait.
                            1 if slot_credited.get(slot) else 0,
                            ack_id,
                        )

                    for ack_id in sorted(
                        aggregate_excess_keys,
                        key=refill_priority,
                    ):
                        if headroom <= 0:
                            break
                        excess_keys = aggregate_excess_keys[
                            ack_id
                        ]
                        start = promoted_counts.get(ack_id, 0)
                        for key in excess_keys[start:]:
                            if headroom <= 0:
                                break
                            amount = Decimal(0)
                            for owner, value in (
                                remaining_deviations.get(
                                    key, []
                                )
                            ):
                                if owner == ack_id:
                                    amount = value
                                    break
                            if (
                                total + amount
                                > aggregate_deviation_cap
                            ):
                                guards = ack_info[ack_id][
                                    "guard_reasons"
                                ]
                                guards[
                                    "aggregate_deviation_cap"
                                ] = guards.get(
                                    "aggregate_deviation_cap",
                                    0,
                                ) + 1
                                continue
                            total += amount
                            promoted.append(key)
                            if ack_id not in (
                                matches.refill_credited
                            ):
                                matches.refill_credited.append(
                                    ack_id
                                )
                            tally(
                                ack_id, "aggregate_cap", -1
                            )
                            headroom -= 1
        return demoted, promoted

    matches.finalize = finalize
    matches.refill_credited = []
    matches._finalized = False
    matches.excess = 0
    matches.excess_by_ack = {}
    matches.aggregate_excess = 0
    matches.deviation_excess = 0
    matches.aggregate_deviation_excess = 0
    matches.provisional_excess = 0
    matches.aggregate_cap = aggregate_cap
    matches.aggregate_deviation_cap = (
        _decimal_text(aggregate_deviation_cap)
        if aggregate_deviation_cap is not None else None
    )
    matches.acknowledged_total = 0
    matches.ack_info = ack_info
    return matches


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


def set_ack_aggregate_cap(db_path, dataset_id, user_id, cap):
    """Set or clear (cap None) the dataset cap on total
    acknowledged warnings per delivery. Owner only, audit-logged
    with counts. Clearing returns to the derived default.
    Returns (True, None) or (False, plain_error)."""
    if cap is not None and (
        not isinstance(cap, int)
        or isinstance(cap, bool)
        or cap < 1
        or cap > MAX_ACK_AGGREGATE_CAP
    ):
        return False, (
            "The dataset acknowledgement cap must be a whole "
            f"number between 1 and {MAX_ACK_AGGREGATE_CAP:,}, or "
            "blank for the derived default."
        )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        previous = row["ack_aggregate_cap"]
        conn.execute(
            "UPDATE datasets SET ack_aggregate_cap = ? WHERE id = ?",
            (cap, dataset_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_aggregate_cap_set",
            "Dataset acknowledgement aggregate cap set",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_aggregate_cap=previous,
            aggregate_cap=cap,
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


def ack_refill_slot_times(db_path, dataset_id):
    """Persisted refill queue time per rule identity, keyed the
    way the matcher keys slots: (column or None, rule)."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT column_name, rule, queue_time"
            " FROM ack_refill_slots WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
    return {
        (row["column_name"] or None, row["rule"]): row["queue_time"]
        for row in rows
    }


def ack_refill_queue(ack_list, slot_queue_times=None):
    """Refill queue order for the dataset page, computed exactly
    as the matcher computes it: acknowledgements sharing a column
    and rule kind share one slot, a slot queues by the latest
    credit-or-creation time among its active members (never ahead
    of the current credit cycle for sleepers, never behind the
    persisted slot clock), never-credited slots go before credited
    ones at equal time, and the oldest member id breaks ties.
    Returns ordered slots with 1-based positions and member ids,
    so the page can show both the order and the grouping."""
    active = [a for a in ack_list if a.get("active")]
    credited_stamps = [
        a["last_refill_at"] for a in active
        if a.get("last_refill_at")
    ]
    sleeper_floor = min(credited_stamps) if credited_stamps else ""
    slots = {}
    for ack in active:
        slot = (ack["column_name"] or None, ack["rule"])
        stamp = ack.get("last_refill_at") or max(
            ack.get("created_at") or "", sleeper_floor)
        entry = slots.setdefault(slot, {
            "column_name": slot[0],
            "rule": slot[1],
            "queue_time": "",
            "credited": False,
            "member_ids": [],
        })
        if stamp > entry["queue_time"]:
            entry["queue_time"] = stamp
        if ack.get("last_refill_at"):
            entry["credited"] = True
        entry["member_ids"].append(ack["id"])
    for slot, stamp in (slot_queue_times or {}).items():
        entry = slots.get(slot)
        if entry is None:
            continue
        if stamp > entry["queue_time"]:
            entry["queue_time"] = stamp
        entry["credited"] = True
    ordered = sorted(
        slots.values(),
        key=lambda e: (
            e["queue_time"],
            1 if e["credited"] else 0,
            min(e["member_ids"]),
        ),
    )
    for position, entry in enumerate(ordered, start=1):
        entry["position"] = position
        entry["member_ids"].sort()
    return ordered


def expire_orphan_refill_slots(db_path, now=None):
    """Delete persisted refill slots whose rule identity has no
    acknowledgement rows left and that have not updated in
    REFILL_SLOT_ORPHAN_DAYS days. A slot with any member rows,
    even revoked ones, is kept: reactivation rejoins at the slot
    stamp. Each expiry is audited to the dataset owner. Returns
    the expired slots."""
    now_dt = now or timeutil.utc_now()
    cutoff = (
        now_dt - timedelta(days=REFILL_SLOT_ORPHAN_DAYS)
    ).isoformat()
    expired = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT s.dataset_id, s.column_name, s.rule,"
            " s.queue_time, s.updated_at, d.user_id,"
            " d.workspace_id"
            " FROM ack_refill_slots s"
            " JOIN datasets d ON d.id = s.dataset_id"
            " WHERE s.updated_at < ?"
            " AND NOT EXISTS ("
            "  SELECT 1 FROM warning_acknowledgements a"
            "  WHERE a.dataset_id = s.dataset_id"
            "  AND a.column_name = s.column_name"
            "  AND a.rule = s.rule)"
            " ORDER BY s.dataset_id, s.column_name, s.rule",
            (cutoff,),
        ).fetchall()
        for row in rows:
            conn.execute(
                "DELETE FROM ack_refill_slots"
                " WHERE dataset_id = ? AND column_name = ?"
                " AND rule = ?",
                (row["dataset_id"], row["column_name"],
                 row["rule"]),
            )
            _audit(
                conn,
                "acknowledgement_refill_slot_expired",
                "Unused refill queue place expired; "
                "no records were deleted",
                row["user_id"],
                row["workspace_id"],
                row["dataset_id"],
            )
            expired.append({
                "dataset_id": row["dataset_id"],
                "column_name": row["column_name"] or None,
                "rule": row["rule"],
                "queue_time": row["queue_time"],
                "updated_at": row["updated_at"],
            })
    return expired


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


def record_ack_matched_counts(
    db_path, matcher, run_id, delivery=True
):
    """Persist each acknowledgement's matched volume on the run
    just saved, for the near-ceiling indicator. Matched includes
    warnings past the ceiling: that volume is exactly what the
    indicator must not hide. On a real delivery, acknowledgements
    that received refill credit are stamped with this run, so
    refill priority rotates to the least recently credited on
    the next delivery; scheduled re-checks never move the
    rotation."""
    ack_info = getattr(matcher, "ack_info", None)
    if not ack_info:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id, info in ack_info.items():
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET last_matched_count = ?,"
                "     last_matched_run_id = ?"
                " WHERE id = ?",
                (info.get("matched", 0), run_id, ack_id),
            )
            # Trend history: one row per delivery the
            # acknowledgement was in force for, pruned to the
            # newest rows so the table stays bounded.
            conn.execute(
                "INSERT INTO ack_matched_history"
                " (acknowledgement_id, run_id, matched_count,"
                "  created_at) VALUES (?, ?, ?, ?)",
                (ack_id, run_id, info.get("matched", 0), _utc_now()),
            )
            conn.execute(
                "DELETE FROM ack_matched_history"
                " WHERE acknowledgement_id = ? AND id NOT IN"
                " (SELECT id FROM ack_matched_history"
                "  WHERE acknowledgement_id = ?"
                "  ORDER BY id DESC LIMIT ?)",
                (ack_id, ack_id, ACK_MATCHED_HISTORY_KEEP),
            )
        if delivery:
            credited_ids = [
                ack_id
                for ack_id in getattr(
                    matcher, "refill_credited", []
                )
                if ack_id in ack_info
            ]
            credited_slots = set()
            for ack_id in credited_ids:
                row = conn.execute(
                    "SELECT dataset_id, column_name, rule"
                    " FROM warning_acknowledgements"
                    " WHERE id = ?",
                    (ack_id,),
                ).fetchone()
                if row is not None:
                    credited_slots.add((
                        row["dataset_id"],
                        row["column_name"],
                        row["rule"],
                    ))
            # Credit lands on the whole rule-identity slot,
            # not only the member that took the refill, so
            # the slot rotates as one queue position. Every
            # member in the dataset is stamped, active or
            # not, so a reactivated member rejoins at the
            # slot stamp instead of its old one, and the
            # persisted slot clock only moves forward.
            now_iso = _utc_now()
            for dataset_id, stored_column, rule in credited_slots:
                conn.execute(
                    "UPDATE warning_acknowledgements"
                    " SET last_refill_at = ?"
                    " WHERE dataset_id = ?"
                    " AND column_name = ? AND rule = ?"
                    " AND (last_refill_at IS NULL"
                    "      OR last_refill_at < ?)",
                    (
                        now_iso, dataset_id, stored_column,
                        rule, now_iso,
                    ),
                )
                conn.execute(
                    "INSERT INTO ack_refill_slots"
                    " (dataset_id, column_name, rule,"
                    "  queue_time, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (dataset_id, column_name, rule)"
                    " DO UPDATE SET"
                    " queue_time = max(queue_time,"
                    "                  excluded.queue_time),"
                    " updated_at = max(updated_at,"
                    "                  excluded.updated_at)",
                    (
                        dataset_id, stored_column, rule,
                        now_iso, now_iso,
                    ),
                )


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


def backfill_legacy_acknowledgements(
    db_path, matcher, run_id, now=None
):
    """Record standard guards on legacy acknowledgements from
    the delivery just saved.

    The delivery itself was judged under the old unlimited
    terms; from the next delivery the recorded ceiling and
    deviation bound apply. Only fields still missing are
    filled, so values the owner set explicitly beforehand are
    kept. The update is conditional on the fields still being
    missing, so concurrent deliveries backfill once. Recorded
    guards stay provisional for ACK_BACKFILL_PROVISIONAL_DAYS:
    the owner can confirm, adjust, or roll back to unlimited,
    and silence auto-confirms with an alert. An
    acknowledgement the owner already rolled back is skipped:
    unlimited is then the explicit choice, not an oversight.
    Backfilling also clears any forced-review deadline.
    Returns one dict per acknowledgement backfilled, for the
    owner alert; the audit entry is written here, metadata
    only.
    """
    now_dt = now or timeutil.utc_now()
    ack_info = getattr(matcher, "ack_info", None)
    if not ack_info:
        return []
    backfilled = []
    cadence_cache = {}
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id, info in ack_info.items():
            if not info.get("legacy"):
                continue
            ack = conn.execute(
                "SELECT a.*, d.user_id, d.workspace_id,"
                " d.name AS dataset_name"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ?",
                (ack_id,),
            ).fetchone()
            if ack is None or ack["revoked_at"]:
                continue
            if ack["backfill_declined_at"]:
                continue
            if ack["scope"] == "next_delivery":
                # It ends with this delivery; recording guards
                # for a next delivery that will never use it
                # would only confuse the alert.
                continue
            numeric = ack["rule"] in NUMERIC_AGGREGATE_RULES
            needs_volume = (
                ack["ceiling"] is None
                or ack["observed_count"] is None
            )
            needs_deviation = (
                numeric and ack["deviation_bound"] is None
            )
            if not needs_volume and not needs_deviation:
                continue
            # Provisional window scales with delivery cadence
            # so a monthly file gets a second delivery before
            # silence confirms limits learned from one file.
            if ack["dataset_id"] not in cadence_cache:
                cadence_cache[ack["dataset_id"]] = (
                    ack_cadence_windows(
                        db_path, ack["dataset_id"]
                    )
                )
            windows = cadence_cache[ack["dataset_id"]]
            provisional_days = windows["provisional_days"]
            provisional_basis = json.dumps(
                cadence_basis_snapshot(
                    windows, "provisional", now=now_dt
                )
            )
            provisional_until = (
                now_dt + timedelta(days=provisional_days)
            ).isoformat()
            matched = info.get("matched", 0)
            observed_count = (
                matched
                if ack["observed_count"] is None
                else ack["observed_count"]
            )
            ceiling = (
                ack_ceiling_for(matched)
                if ack["ceiling"] is None
                else ack["ceiling"]
            )
            observed_deviation = _decimal_or_none(
                ack["observed_deviation"]
            )
            deviation_bound = _decimal_or_none(
                ack["deviation_bound"]
            )
            bounds_by_group = ack["deviation_bounds_by_group"]
            if needs_deviation:
                deviations = info.get(
                    "backfill_deviations", {}
                )
                numeric_deviations = [
                    number for number in deviations.values()
                    if number is not None
                ]
                observed_deviation = max(
                    numeric_deviations, key=abs,
                    default=Decimal(0),
                )
                deviation_bound = ack_deviation_bound_for(
                    abs(observed_deviation)
                )
                if (
                    ack["rule"] == "group_sum_equals"
                    and ack["group_value"] is None
                ):
                    per_group = {
                        name: (
                            number
                            if number is not None
                            else Decimal(0),
                            ack_deviation_bound_for(
                                abs(
                                    number
                                    if number is not None
                                    else Decimal(0)
                                )
                            ),
                        )
                        for name, number in deviations.items()
                        if name is not None
                    }
                    bounds_by_group = (
                        _deviation_bounds_by_group_text(per_group)
                        if per_group else None
                    )
            cur = conn.execute(
                "UPDATE warning_acknowledgements SET"
                " observed_count = ?, ceiling = ?,"
                " observed_deviation = ?, deviation_bound = ?,"
                " deviation_bounds_by_group = ?,"
                " backfilled_at = ?,"
                " backfill_provisional_until = ?,"
                " provisional_basis = ?,"
                " backfill_confirmed_at = NULL,"
                " review_deadline_at = NULL,"
                " review_basis = NULL,"
                " review_warned_at = NULL,"
                " review_paused_alerted_at = NULL,"
                " review_snoozed_at = NULL,"
                " review_snooze_reason = NULL"
                " WHERE id = ? AND revoked_at IS NULL"
                " AND backfill_declined_at IS NULL"
                " AND (ceiling IS NULL"
                "      OR observed_count IS NULL"
                "      OR (? AND deviation_bound IS NULL))",
                (
                    observed_count,
                    ceiling,
                    (
                        _decimal_text(observed_deviation)
                        if observed_deviation is not None
                        else None
                    ),
                    (
                        _decimal_text(deviation_bound)
                        if deviation_bound is not None
                        else None
                    ),
                    bounds_by_group,
                    now_dt.isoformat(),
                    provisional_until,
                    provisional_basis,
                    ack_id,
                    1 if numeric else 0,
                ),
            )
            if cur.rowcount == 0:
                continue
            _record_snapshot_history(
                conn, ack_id, "provisional",
                "provisional_recorded", provisional_basis,
                provisional_until, now_dt.isoformat(),
            )
            if ack["review_deadline_at"]:
                _record_snapshot_history(
                    conn, ack_id, "review",
                    "review_deadline_cleared",
                    ack["review_basis"],
                    ack["review_deadline_at"],
                    now_dt.isoformat(),
                )
            _audit(
                conn,
                "warning_acknowledgement_backfilled",
                "Legacy warning acknowledgement guards recorded",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack_id,
                run_id=run_id,
                observed_count=observed_count,
                ceiling=ceiling,
                deviation_bounded=deviation_bound is not None,
            )
            backfilled.append({
                "id": ack_id,
                "dataset_id": ack["dataset_id"],
                "dataset_name": ack["dataset_name"],
                "column_name": ack["column_name"],
                "rule": ack["rule"],
                "observed_count": observed_count,
                "ceiling": ceiling,
                "deviation_bound": (
                    _decimal_text(deviation_bound)
                    if deviation_bound is not None else None
                ),
                "provisional_until": provisional_until,
            })
    return backfilled


def _provisional_ack(conn, ack_id, dataset_id, user_id, now_iso):
    """(dataset row, ack row, error) for provisional actions."""
    row = _owned_dataset(conn, dataset_id, user_id)
    if row is None:
        return None, None, "Dataset not found."
    ack = conn.execute(
        "SELECT * FROM warning_acknowledgements"
        " WHERE id = ? AND dataset_id = ?",
        (ack_id, dataset_id),
    ).fetchone()
    if ack is None or not _ack_is_active(
        ack, row["current_contract_version_id"], now_iso
    ):
        return row, None, "That acknowledgement is no longer active."
    if not ack["backfill_provisional_until"]:
        return row, None, (
            "That acknowledgement has no provisional recorded "
            "limits to review."
        )
    return row, ack, None


def confirm_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Owner confirms provisional recorded guards as final.
    Returns (True, None) or (False, plain_error). Audited."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " backfill_provisional_until = NULL,"
            " backfill_confirmed_at = ? WHERE id = ?",
            (now_iso, ack_id),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_confirmed", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_confirmed",
            "Provisional acknowledgement limits confirmed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            ceiling=ack["ceiling"],
            deviation_bounded=ack["deviation_bound"] is not None,
        )
        return True, None


def adjust_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id,
    ceiling=None, deviation_bound=None, now=None,
):
    """Owner replaces provisional recorded guards with explicit
    values (either may be set; at least one is required) and
    confirms them in the same action. Unlike the raise
    routes, adjusting may lower a limit the backfill recorded
    from an anomalous delivery. Audited with the values set.
    Returns (True, None) or (False, plain_error)."""
    if ceiling is None and deviation_bound is None:
        return False, (
            "Enter a ceiling, a deviation bound, or both to "
            "adjust the provisional limits."
        )
    if ceiling is not None and (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or ceiling < 1
        or ceiling > MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{MAX_ACK_CEILING:,}."
        )
    parsed_bound = None
    if deviation_bound is not None:
        parsed_bound = _decimal_or_none(deviation_bound)
        if (
            parsed_bound is None
            or parsed_bound <= 0
            or parsed_bound > MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The deviation bound must be a number above 0 "
                "and at most "
                f"{_decimal_text(MAX_ACK_DEVIATION_BOUND)}."
            )
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        if (
            parsed_bound is not None
            and ack["rule"] not in NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound "
                "to adjust."
            )
        new_ceiling = (
            ceiling if ceiling is not None else ack["ceiling"]
        )
        new_bound = (
            _decimal_text(parsed_bound)
            if parsed_bound is not None
            else ack["deviation_bound"]
        )
        per_group = _parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        bounds_by_group = ack["deviation_bounds_by_group"]
        if parsed_bound is not None and per_group:
            # The adjusted bound caps every group but never
            # raises one: a group recorded tighter than the
            # adjusted value keeps its tighter bound, so
            # adjusting cannot silently loosen any group.
            bounds_by_group = _deviation_bounds_by_group_text({
                name: (observed, min(bound, parsed_bound))
                for name, (observed, bound)
                in per_group.items()
            })
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " ceiling = ?, deviation_bound = ?,"
            " deviation_bounds_by_group = ?,"
            " backfill_provisional_until = NULL,"
            " backfill_confirmed_at = ? WHERE id = ?",
            (
                new_ceiling,
                new_bound,
                bounds_by_group,
                now_iso,
                ack_id,
            ),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_adjusted", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_adjusted",
            "Provisional acknowledgement limits adjusted",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=ack["ceiling"],
            ceiling=new_ceiling,
            previous_deviation_bound=ack["deviation_bound"],
            deviation_bound=new_bound,
        )
        return True, None


def rollback_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Owner rolls provisional recorded guards back to
    unlimited. The acknowledgement stays active on the old
    terms and later deliveries do not re-record guards: the
    decline is explicit and audited. Returns (True, None) or
    (False, plain_error)."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " observed_count = NULL, ceiling = NULL,"
            " observed_deviation = NULL,"
            " deviation_bound = NULL,"
            " deviation_bounds_by_group = NULL,"
            " materiality_percent = NULL,"
            " backfilled_at = NULL,"
            " backfill_provisional_until = NULL,"
            " provisional_basis = NULL,"
            " backfill_declined_at = ? WHERE id = ?",
            (now_iso, ack_id),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_rolled_back",
            ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_rolled_back",
            "Provisional acknowledgement limits rolled back",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=ack["ceiling"],
            previous_deviation_bound=ack["deviation_bound"],
        )
        return True, None


def provisional_backfills_expiring(db_path, now=None, days=3):
    """Provisional recorded guards whose auto-confirm date
    falls within the next days, for the reminder alert."""
    now = now or timeutil.utc_now()
    until = (now + timedelta(days=days)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until > ?"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now.isoformat(), until),
        ).fetchall()
    return [dict(row) for row in rows]


def confirm_expired_provisional_backfills(db_path, now=None):
    """Auto-confirm provisional guards whose review window has
    passed. Returns one dict per acknowledgement confirmed,
    for the owner alert; audited here, metadata only. Sample
    datasets are excluded like other acknowledgement alerts.
    """
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    confirmed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT a.*, d.user_id, d.workspace_id,"
            " d.name AS dataset_name, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now_iso,),
        ).fetchall()
        for ack in rows:
            if _is_sample_contract_json(ack["contract_json"]):
                continue
            cur = conn.execute(
                "UPDATE warning_acknowledgements SET"
                " backfill_provisional_until = NULL,"
                " backfill_confirmed_at = ?"
                " WHERE id = ?"
                " AND backfill_provisional_until IS NOT NULL"
                " AND backfill_provisional_until <= ?",
                (now_iso, ack["id"], now_iso),
            )
            if cur.rowcount == 0:
                continue
            _record_snapshot_history(
                conn, ack["id"], "provisional",
                "provisional_auto_confirmed",
                ack["provisional_basis"],
                ack["backfill_provisional_until"], now_iso,
            )
            _audit(
                conn,
                "warning_acknowledgement_backfill_auto_confirmed",
                "Provisional acknowledgement limits "
                "auto-confirmed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                ceiling=ack["ceiling"],
                deviation_bounded=(
                    ack["deviation_bound"] is not None
                ),
            )
            confirmed.append({
                "id": ack["id"],
                "dataset_id": ack["dataset_id"],
                "dataset_name": ack["dataset_name"],
                "column_name": ack["column_name"],
                "rule": ack["rule"],
                "ceiling": ack["ceiling"],
                "deviation_bound": ack["deviation_bound"],
            })
    return confirmed


def set_ack_review_deadline(
    db_path, ack_id, deadline_iso, basis=None
):
    """Stamp a forced-review deadline once, with the cadence
    basis snapshot behind it. Returns True when this call
    set it."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ?, review_basis = ?"
            " WHERE id = ? AND review_deadline_at IS NULL"
            " AND revoked_at IS NULL AND consumed_at IS NULL",
            (
                deadline_iso,
                json.dumps(basis) if basis else None,
                ack_id,
            ),
        )
        if cur.rowcount > 0:
            _record_snapshot_history(
                conn, ack_id, "review",
                "review_deadline_set", basis, deadline_iso,
                _utc_now(),
            )
        return cur.rowcount > 0


def mark_ack_review_alerted(db_path, ack, kind, now=None):
    """Record one forced-review alert (warned or paused)
    exactly once. Returns True when this call marked it.
    The pause is audited; the warning is an alert only."""
    column = {
        "review_warned": "review_warned_at",
        "review_paused": "review_paused_alerted_at",
    }[kind]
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
        if kind == "review_paused":
            _audit(
                conn,
                "warning_acknowledgement_review_paused",
                "Legacy warning acknowledgement paused at "
                "its review deadline",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def snooze_ack_review_deadline(
    db_path, ack_id, dataset_id, user_id, reason, now=None
):
    """Snooze one forced-review deadline once, for one cadence
    window, with the owner's reason recorded on the
    acknowledgement (never in alerts or audit metadata).
    Extends from the later of now and the current deadline, so
    snoozing a paused acknowledgement resumes it. Returns
    (True, new_deadline_iso) or (False, plain_error)."""
    reason = (reason or "").strip()
    if not reason:
        return False, (
            "Enter a short reason for snoozing this review "
            "deadline."
        )
    if len(reason) > 200:
        return False, (
            "Keep the snooze reason to 200 characters or fewer."
        )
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
            return False, (
                "That acknowledgement is no longer active."
            )
        if not ack["review_deadline_at"] or not ack_is_legacy(
            dict(ack)
        ):
            return False, (
                "That acknowledgement has no review deadline "
                "to snooze."
            )
        if ack["review_snoozed_at"]:
            return False, (
                "This review deadline was already snoozed "
                "once. Set explicit limits, deliver a real "
                "file, or archive the dataset instead."
            )
        windows = ack_cadence_windows(db_path, dataset_id)
        window_days = windows["review_days"]
        review_basis = json.dumps(
            cadence_basis_snapshot(
                windows, "review", now=now_dt
            )
        )
        base = max(now_iso, ack["review_deadline_at"])
        new_deadline = (
            datetime.fromisoformat(base)
            + timedelta(days=window_days)
        ).isoformat()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = ?,"
            " review_basis = ?,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL,"
            " review_snoozed_at = ?,"
            " review_snooze_reason = ?"
            " WHERE id = ? AND review_snoozed_at IS NULL"
            " AND review_deadline_at IS NOT NULL",
            (
                new_deadline, review_basis, now_iso, reason,
                ack_id,
            ),
        )
        if cur.rowcount == 0:
            return False, (
                "This review deadline was already snoozed "
                "once."
            )
        _record_snapshot_history(
            conn, ack_id, "review", "review_snoozed",
            review_basis, new_deadline, now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_review_snoozed",
            "Legacy warning acknowledgement review deadline "
            "snoozed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            snooze_window_days=window_days,
        )
        return True, new_deadline


def clear_ack_review_deadline(db_path, ack, now=None):
    """Clear a forced-review deadline because the dataset
    stopped being scheduled-only (schedule disabled or a
    source URL set), so a real delivery can record limits
    again. Audited; returns True when this call cleared it.
    The snooze marker is kept, so toggling configuration
    cannot mint a fresh snooze. A paused acknowledgement is
    never cleared this way: the pause persists until
    explicit limits, a real delivery, or a snooze."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute(
            "SELECT review_deadline_at, review_basis"
            " FROM warning_acknowledgements WHERE id = ?",
            (ack["id"],),
        ).fetchone()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = NULL,"
            " review_basis = NULL,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL"
            " WHERE id = ? AND review_deadline_at IS NOT NULL"
            " AND review_deadline_at > ?",
            (ack["id"], _utc_now()),
        )
        if cur.rowcount == 0:
            return False
        _record_snapshot_history(
            conn, ack["id"], "review",
            "review_deadline_cleared",
            before["review_basis"] if before else None,
            before["review_deadline_at"] if before else None,
            _utc_now(),
        )
        _audit(
            conn,
            "warning_acknowledgement_review_deadline_cleared",
            "Legacy warning acknowledgement review deadline "
            "cleared",
            ack["user_id"],
            ack["workspace_id"],
            ack["dataset_id"],
            acknowledgement_id=ack["id"],
        )
        return True


def set_dataset_archived(
    db_path, dataset_id, user_id, archived, now=None
):
    """Archive or unarchive a dataset. Archiving keeps all
    data and stops scheduling, freshness and acknowledgement
    lifecycle alerts. Review deadlines and provisional
    windows freeze: unarchiving shifts them by the archived
    duration, so remaining time is preserved and archive
    cycles cannot mint fresh windows or snoozes. Owner only,
    audited. Returns (True, None) or (False, plain_error)."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        if archived and row["archived_at"]:
            return False, "That dataset is already archived."
        if not archived and not row["archived_at"]:
            return False, "That dataset is not archived."
        conn.execute(
            "UPDATE datasets SET archived_at = ? WHERE id = ?",
            (now_iso if archived else None, dataset_id),
        )
        if not archived and row["archived_at"]:
            frozen = (
                datetime.fromisoformat(now_iso)
                - datetime.fromisoformat(row["archived_at"])
            )
            if frozen.total_seconds() > 0:
                for column in (
                    "review_deadline_at",
                    "backfill_provisional_until",
                ):
                    rows = conn.execute(
                        f"SELECT id, {column} AS stamp"
                        " FROM warning_acknowledgements"
                        f" WHERE dataset_id = ?"
                        f" AND {column} IS NOT NULL",
                        (dataset_id,),
                    ).fetchall()
                    for ack_row in rows:
                        shifted = (
                            datetime.fromisoformat(
                                ack_row["stamp"]
                            )
                            + frozen
                        ).isoformat()
                        conn.execute(
                            "UPDATE warning_acknowledgements"
                            f" SET {column} = ? WHERE id = ?",
                            (shifted, ack_row["id"]),
                        )
        _audit(
            conn,
            "dataset_archived" if archived
            else "dataset_unarchived",
            "Dataset archived" if archived
            else "Dataset unarchived",
            user_id,
            row["workspace_id"],
            dataset_id,
        )
        return True, None


def set_ack_aggregate_deviation_cap(
    db_path, dataset_id, user_id, cap
):
    """Set or clear (cap None) the dataset cap on total
    acknowledged absolute deviation per delivery. Owner only,
    audit-logged with the values set. Clearing returns to the
    derived default. Returns (True, None) or
    (False, plain_error)."""
    parsed = None
    if cap is not None:
        parsed = _decimal_or_none(cap)
        if (
            parsed is None
            or parsed <= 0
            or parsed > MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The dataset aggregate deviation cap must be "
                "a number above 0 and at most "
                f"{_decimal_text(MAX_ACK_DEVIATION_BOUND)}, "
                "or blank for the derived default."
            )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        previous = row["ack_aggregate_deviation_cap"]
        value = (
            _decimal_text(parsed) if parsed is not None else None
        )
        conn.execute(
            "UPDATE datasets"
            " SET ack_aggregate_deviation_cap = ?"
            " WHERE id = ?",
            (value, dataset_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_aggregate_deviation_cap_set",
            "Dataset acknowledgement aggregate deviation "
            "cap set",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_aggregate_deviation_cap=previous,
            aggregate_deviation_cap=value,
        )
        return True, None


def ack_review_queue(db_path, user_id, now=None):
    """Acknowledgements awaiting an owner decision, per
    dataset, for the digest review queue: provisional
    recorded limits awaiting confirm, adjust, or rollback,
    and legacy acknowledgements with a forced-review
    deadline (paused ones counted apart). Returns
    {dataset_id: {provisional, review_deadline,
    review_paused, earliest_deadline}}."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " AND (a.backfill_provisional_until IS NOT NULL"
            "      OR a.review_deadline_at IS NOT NULL)"
            " AND d.archived_at IS NULL"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        if _is_sample_contract_json(row["contract_json"]):
            continue
        entry = result.setdefault(row["dataset_id"], {
            "provisional": 0,
            "review_deadline": 0,
            "review_paused": 0,
            "earliest_deadline": None,
        })
        deadlines = []
        if row["backfill_provisional_until"]:
            entry["provisional"] += 1
            deadlines.append(row["backfill_provisional_until"])
        if row["review_deadline_at"] and ack_is_legacy(row):
            if ack_review_paused(row, now_iso):
                entry["review_paused"] += 1
            else:
                entry["review_deadline"] += 1
            deadlines.append(row["review_deadline_at"])
        for deadline in deadlines:
            if (
                entry["earliest_deadline"] is None
                or deadline < entry["earliest_deadline"]
            ):
                entry["earliest_deadline"] = deadline
    return {
        dataset_id: entry
        for dataset_id, entry in result.items()
        if entry["provisional"]
        or entry["review_deadline"]
        or entry["review_paused"]
    }


def near_ceiling_acknowledgements(db_path, user_id, now=None):
    """Active acknowledgements whose latest matched volume is
    within the near-ceiling share of their ceiling, per dataset,
    for the digest. Returns {dataset_id: [entry, ...]} with the
    numbers shown; sample datasets are excluded by the caller."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.* FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.ceiling IS NOT NULL"
            " AND a.last_matched_count IS NOT NULL"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        entry = dict(row)
        if ack_near_ceiling(entry):
            result.setdefault(entry["dataset_id"], []).append(entry)
    return result


def upcoming_ack_expiries(db_path, user_id, now=None, days=7):
    """Active acknowledgements expiring within the next days,
    per dataset, for the digest. Returns {dataset_id: count}."""
    now_dt = now or timeutil.utc_now()
    horizon = (now_dt + timedelta(days=days)).isoformat()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.dataset_id, COUNT(*) AS n"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.expires_at IS NOT NULL"
            " AND a.expires_at > ? AND a.expires_at <= ?"
            " GROUP BY a.dataset_id",
            (user_id, now_iso, horizon),
        ).fetchall()
    return {row["dataset_id"]: row["n"] for row in rows}


def latest_warning_groups(db_path, dataset_id, limit=50):
    """Warning groups on the latest run, for acknowledge forms.

    Grouped by column, rule, exact value, group identity, and
    acknowledged mark from the retained violation list. When the
    run's list was truncated
    the groups may be partial; the run row says so and the page
    discloses it. Returns (run_id, groups, truncated)."""
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id, violation_metadata_json FROM runs"
            " WHERE dataset_id = ? ORDER BY created_at DESC, id DESC"
            " LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return None, [], False
        rows = conn.execute(
            """
            SELECT column_name AS column, rule, value, acknowledged,
                   group_value, group_by, rule_fingerprint,
                   COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND severity = 'warning'
            GROUP BY column_name, rule, value, acknowledged,
                     group_value, group_by, rule_fingerprint
            ORDER BY acknowledged, count DESC, column_name, rule, value
            LIMIT ?
            """,
            (latest["id"], limit),
        ).fetchall()
    truncated = False
    if latest["violation_metadata_json"]:
        truncated = bool(
            json.loads(latest["violation_metadata_json"]).get(
                "violations_truncated"
            )
        )
    groups = []
    for row in rows:
        group = dict(row)
        group["acknowledged"] = bool(group["acknowledged"])
        group["run_id"] = latest["id"]
        groups.append(group)
    # The violation flag is a run-time snapshot: a warning
    # acknowledged after that run still offered an Acknowledge
    # button, and resubmitting only earned an overlap error.
    # Mark groups an active acknowledgement already covers.
    now_iso = timeutil.utc_now().isoformat()
    with _connect(db_path) as conn:
        dataset = conn.execute(
            "SELECT current_contract_version_id FROM datasets"
            " WHERE id = ?", (dataset_id,)).fetchone()
        acks = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ?", (dataset_id,)).fetchall()
    version = (dataset["current_contract_version_id"]
               if dataset else None)
    active = [ack for ack in acks
              if _ack_status(ack, version, now_iso) == "active"]
    for group in groups:
        if group["acknowledged"]:
            continue
        for ack in active:
            if (ack["column_name"] or "") != (group["column"] or ""):
                continue
            if ack["rule"] != group["rule"]:
                continue
            if ack["value"] is not None and \
                    ack["value"] != group["value"]:
                continue
            if ack["group_value"] is not None and \
                    ack["group_value"] != group["group_value"]:
                continue
            group["acknowledged"] = True
            break
    return latest["id"], groups, truncated
