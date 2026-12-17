"""Acknowledgement constants and pure helpers (track FI).

Extracted verbatim from acks.py; acks re-exports every name here
so existing callers are unchanged. Leaf module: imports dbconn,
timeutil, and the standard library only. Patch constants and
helpers here, not on acks, when a test needs to change behavior.
"""

import json
import math
import statistics
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext

import dbconn
import timeutil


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


