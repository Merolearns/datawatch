"""Acknowledgement constants and pure helpers (track FI).

Extracted verbatim from acks.py; acks re-exports every name here
so existing callers are unchanged. Leaf module: imports dbconn,
timeutil, and the standard library only. Patch constants and
helpers here, not on acks, when a test needs to change behavior.
"""

import json
from decimal import Decimal

import dbconn
import timeutil


REFILL_SLOT_ORPHAN_DAYS = 180


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


_connect = dbconn.connect

# Track JA: cadence windows live in ack_cadence.py; re-exported
# here so every existing caller is unchanged.
import ack_cadence as _ack_cadence_module
ACK_BACKFILL_PROVISIONAL_DAYS = _ack_cadence_module.ACK_BACKFILL_PROVISIONAL_DAYS
ACK_REVIEW_DEADLINE_DAYS = _ack_cadence_module.ACK_REVIEW_DEADLINE_DAYS
ACK_REVIEW_WARNING_DAYS = _ack_cadence_module.ACK_REVIEW_WARNING_DAYS
ACK_PROVISIONAL_MAX_DAYS = _ack_cadence_module.ACK_PROVISIONAL_MAX_DAYS
ACK_REVIEW_MAX_DAYS = _ack_cadence_module.ACK_REVIEW_MAX_DAYS
ACK_CADENCE_HEADROOM_DAYS = _ack_cadence_module.ACK_CADENCE_HEADROOM_DAYS
MAX_EXPECTED_INTERVAL_DAYS = _ack_cadence_module.MAX_EXPECTED_INTERVAL_DAYS
ack_window_days = _ack_cadence_module.ack_window_days
dataset_delivery_interval_days = _ack_cadence_module.dataset_delivery_interval_days
ack_cadence_windows = _ack_cadence_module.ack_cadence_windows
cadence_basis_snapshot = _ack_cadence_module.cadence_basis_snapshot
_parse_cadence_basis = _ack_cadence_module._parse_cadence_basis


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
MAX_ACK_DEVIATION_BOUND = Decimal("1000000000000000")
# Track LB: deviation constants and helpers live in
# ack_deviation.py; re-exported here so every existing caller
# is unchanged.
import ack_deviation as _ack_deviation_module
ACK_DEVIATION_MULTIPLIER = _ack_deviation_module.ACK_DEVIATION_MULTIPLIER
ACK_DEVIATION_FLOOR = _ack_deviation_module.ACK_DEVIATION_FLOOR
NUMERIC_AGGREGATE_RULES = _ack_deviation_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_deviation_module._decimal_or_none
_decimal_text = _ack_deviation_module._decimal_text
ack_deviation_bound_for = _ack_deviation_module.ack_deviation_bound_for
_parse_deviation_bounds_by_group = (
    _ack_deviation_module._parse_deviation_bounds_by_group
)
_deviation_bounds_by_group_text = (
    _ack_deviation_module._deviation_bounds_by_group_text
)
ack_aggregate_deviation_cap_for = (
    _ack_deviation_module.ack_aggregate_deviation_cap_for
)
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


_ACK_RULE_TO_SEVERITY_KIND = {
    "required": "required",
    "type": "type",
    "range": "range",
    "pattern": "pattern",
    "allowed": "allowed",
    "unique": "unique",
    "missing_column": "missing",
}


