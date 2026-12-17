"""Track FI: ack constants and pure helpers extracted to ack_core."""

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import ack_core
import acks
import dbconn
import store
import timeutil

NAMES = [
    "REFILL_SLOT_ORPHAN_DAYS", "_utc_now", "_connect", "ACK_SCOPES",
    "MAX_ACTIVE_ACKNOWLEDGEMENTS", "MAX_ACK_NOTE",
    "ACK_GROWTH_MULTIPLIER", "ACK_GROWTH_HEADROOM", "MAX_ACK_CEILING",
    "ACK_EXPIRY_WARNING_DAYS", "ACK_ALERT_RECENT_DAYS",
    "ACK_NEAR_CEILING_SHARE", "MAX_ACK_AGGREGATE_CAP",
    "ACK_DEVIATION_MULTIPLIER", "ACK_DEVIATION_FLOOR",
    "MAX_ACK_DEVIATION_BOUND", "NUMERIC_AGGREGATE_RULES",
    "MAX_ACK_MATERIALITY_PERCENT", "ACK_MATCHED_HISTORY_KEEP",
    "ACK_MATCHED_TREND_SHOW", "ACK_SNAPSHOT_HISTORY_SHOW",
    "ACK_SNAPSHOT_HISTORY_KEEP", "ACK_BACKFILL_PROVISIONAL_DAYS",
    "ACK_REVIEW_DEADLINE_DAYS", "ACK_REVIEW_WARNING_DAYS",
    "ACK_PROVISIONAL_MAX_DAYS", "ACK_REVIEW_MAX_DAYS",
    "ACK_CADENCE_HEADROOM_DAYS", "MAX_EXPECTED_INTERVAL_DAYS",
    "_ACK_RULE_TO_SEVERITY_KIND", "_is_sample_contract",
    "_is_sample_contract_json", "_owned_dataset", "ack_window_days",
    "dataset_delivery_interval_days", "ack_cadence_windows",
    "cadence_basis_snapshot", "_parse_cadence_basis",
    "ack_near_ceiling", "ack_ceiling_for", "_decimal_or_none",
    "_decimal_text", "ack_deviation_bound_for",
    "_parse_deviation_bounds_by_group",
    "_deviation_bounds_by_group_text", "ack_aggregate_cap_for",
    "ack_is_legacy", "ack_review_paused",
    "ack_aggregate_deviation_cap_for",
]


def test_identity_across_acks_and_store():
    assert len(NAMES) == 49
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_core, name), name
        assert getattr(store, name) is getattr(ack_core, name), name
    assert ack_core._connect is dbconn.connect
    assert ack_core._utc_now is timeutil.utc_now_iso
    assert ack_core.MAX_ACK_CEILING == 1_000_000
    assert ack_core.ACK_SCOPES == (
        "next_delivery", "days_30", "until_contract_change")


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_core; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_helper_round_trip_through_acks():
    assert acks.ack_ceiling_for(5) == 15
    assert acks.ack_ceiling_for(100) == 200
    assert acks.ack_deviation_bound_for(Decimal("3")) == Decimal("6")
    assert acks.ack_window_days(30, 14, 120) == 63
    assert acks._decimal_or_none("2.5") == Decimal("2.5")
    assert acks._decimal_or_none("junk") is None
    bounds = {"group-a": (Decimal("2"), Decimal("4"))}
    text = acks._deviation_bounds_by_group_text(bounds)
    assert acks._parse_deviation_bounds_by_group(text) == bounds


def test_aggregate_cap_helpers():
    acks_list = [
        {"ceiling": 10, "status": "active"},
        {"ceiling": 30, "status": "active"},
    ]
    cap = ack_core.ack_aggregate_cap_for(None, acks_list)
    assert cap == acks.ack_aggregate_cap_for(None, acks_list)
    assert ack_core.ack_aggregate_cap_for(7, acks_list) == 7
