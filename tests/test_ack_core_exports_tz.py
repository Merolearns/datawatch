"""Track TZ pins: the track FI binding group of the acks
facade (constants and pure helpers from ack_core) lives in
ack_core_exports.py. acks binds the names from the leaf and
store binds them from acks; identity holds at every hop.
Patch the constants and bodies in ack_core, the canonical
module; patching a name on the leaf or on acks replaces
only that facade binding.
"""

import json
import pickle
import subprocess
import sys
from decimal import Decimal

import ack_core
import ack_core_exports
import acks
import store

NAMES = (
    "REFILL_SLOT_ORPHAN_DAYS",
    "_utc_now",
    "_connect",
    "_is_sample_contract",
    "_is_sample_contract_json",
    "_owned_dataset",
    "ACK_SCOPES",
    "MAX_ACTIVE_ACKNOWLEDGEMENTS",
    "MAX_ACK_NOTE",
    "ACK_GROWTH_MULTIPLIER",
    "ACK_GROWTH_HEADROOM",
    "MAX_ACK_CEILING",
    "ACK_EXPIRY_WARNING_DAYS",
    "ACK_ALERT_RECENT_DAYS",
    "ACK_NEAR_CEILING_SHARE",
    "MAX_ACK_AGGREGATE_CAP",
    "ACK_DEVIATION_MULTIPLIER",
    "ACK_DEVIATION_FLOOR",
    "MAX_ACK_DEVIATION_BOUND",
    "NUMERIC_AGGREGATE_RULES",
    "MAX_ACK_MATERIALITY_PERCENT",
    "ACK_MATCHED_HISTORY_KEEP",
    "ACK_MATCHED_TREND_SHOW",
    "ACK_SNAPSHOT_HISTORY_SHOW",
    "ACK_SNAPSHOT_HISTORY_KEEP",
    "ACK_BACKFILL_PROVISIONAL_DAYS",
    "ACK_REVIEW_DEADLINE_DAYS",
    "ACK_REVIEW_WARNING_DAYS",
    "ACK_PROVISIONAL_MAX_DAYS",
    "ACK_REVIEW_MAX_DAYS",
    "ACK_CADENCE_HEADROOM_DAYS",
    "MAX_EXPECTED_INTERVAL_DAYS",
    "ack_window_days",
    "dataset_delivery_interval_days",
    "ack_cadence_windows",
    "cadence_basis_snapshot",
    "_parse_cadence_basis",
    "ack_near_ceiling",
    "ack_ceiling_for",
    "_decimal_or_none",
    "_decimal_text",
    "ack_deviation_bound_for",
    "_parse_deviation_bounds_by_group",
    "_deviation_bounds_by_group_text",
    "ack_aggregate_cap_for",
    "ack_is_legacy",
    "ack_review_paused",
    "ack_aggregate_deviation_cap_for",
    "_ACK_RULE_TO_SEVERITY_KIND",
)


def test_leaf_binds_ack_core_objects():
    for name in NAMES:
        assert getattr(ack_core_exports, name) is getattr(ack_core, name), name


def test_identity_chain_leaf_acks_store():
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_core_exports, name), name
        assert getattr(store, name) is getattr(ack_core_exports, name), name


def test_canonical_module_homes():
    assert ack_core_exports.ack_is_legacy.__module__ == "ack_core"
    assert ack_core_exports.ack_review_paused.__module__ == "ack_core"
    assert ack_core_exports._is_sample_contract.__module__ == "ack_core"
    assert ack_core_exports._owned_dataset.__module__ == "ack_core"
    assert ack_core_exports.ack_window_days.__module__ == "ack_cadence"
    assert ack_core_exports.cadence_basis_snapshot.__module__ == "ack_cadence"
    assert ack_core_exports.ack_near_ceiling.__module__ == "ack_growth"
    assert ack_core_exports.ack_ceiling_for.__module__ == "ack_growth"
    assert ack_core_exports._decimal_or_none.__module__ == "ack_deviation"
    assert ack_core_exports.ack_deviation_bound_for.__module__ == "ack_deviation"
    import dbconn
    import timeutil

    assert ack_core_exports._connect is dbconn.connect
    assert ack_core_exports._utc_now is timeutil.utc_now_iso


def test_shared_mutable_state_identity_and_contents():
    assert (
        ack_core_exports._ACK_RULE_TO_SEVERITY_KIND
        is ack_core._ACK_RULE_TO_SEVERITY_KIND
        is acks._ACK_RULE_TO_SEVERITY_KIND
        is store._ACK_RULE_TO_SEVERITY_KIND
    )
    assert ack_core_exports._ACK_RULE_TO_SEVERITY_KIND == {
        "required": "required",
        "type": "type",
        "range": "range",
        "pattern": "pattern",
        "allowed": "allowed",
        "unique": "unique",
        "missing_column": "missing",
    }
    assert ack_core_exports.NUMERIC_AGGREGATE_RULES == frozenset(
        ("sum_equals", "balance", "total_band", "group_sum_equals")
    )


def test_exact_constant_values():
    assert ack_core_exports.ACK_SCOPES == (
        "next_delivery",
        "days_30",
        "until_contract_change",
    )
    assert ack_core_exports.MAX_ACTIVE_ACKNOWLEDGEMENTS == 100
    assert ack_core_exports.MAX_ACK_NOTE == 500
    assert ack_core_exports.REFILL_SLOT_ORPHAN_DAYS == 180
    assert ack_core_exports.MAX_ACK_CEILING == 1_000_000
    assert ack_core_exports.MAX_ACK_AGGREGATE_CAP == 100_000_000
    assert ack_core_exports.MAX_ACK_DEVIATION_BOUND == Decimal(
        "1000000000000000"
    )
    assert ack_core_exports.MAX_ACK_MATERIALITY_PERCENT == Decimal("1000")
    assert ack_core_exports.ACK_MATCHED_HISTORY_KEEP == 50
    assert ack_core_exports.ACK_MATCHED_TREND_SHOW == 5
    assert ack_core_exports.ACK_SNAPSHOT_HISTORY_SHOW == 20
    assert ack_core_exports.ACK_SNAPSHOT_HISTORY_KEEP == 200
    assert ack_core_exports.ACK_EXPIRY_WARNING_DAYS == 3
    assert ack_core_exports.ACK_ALERT_RECENT_DAYS == 7


def test_leaf_isolation_subprocess():
    code = (
        "import ack_core_exports, sys\n"
        "assert 'acks' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_canonical_path():
    blob = pickle.dumps(ack_core_exports.ack_is_legacy, protocol=2)
    assert pickle.loads(blob) is ack_core.ack_is_legacy
    blob = pickle.dumps(ack_core_exports.ack_ceiling_for, protocol=2)
    assert pickle.loads(blob) is ack_core.ack_ceiling_for


def test_pickle_by_leaf_path_in_subprocess():
    code = (
        "import pickle\n"
        "import ack_core_exports\n"
        "fn = ack_core_exports.ack_is_legacy\n"
        "fn.__module__ = 'ack_core_exports'\n"
        "blob = pickle.dumps(fn, protocol=2)\n"
        "fn.__module__ = 'ack_core'\n"
        "assert pickle.loads(blob) is ack_core_exports.ack_is_legacy\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_sample_contract_round_trips():
    for namespace in (ack_core_exports, acks, store):
        assert namespace._is_sample_contract({"sample": True}) is True
        assert namespace._is_sample_contract({"sample": False}) is False
        assert namespace._is_sample_contract("nope") is False
        assert namespace._is_sample_contract_json('{"sample": true}') is True
        assert namespace._is_sample_contract_json('{"sample": false}') is False
        assert namespace._is_sample_contract_json("not json") is False


def test_owned_dataset_round_trip(tmp_path):
    db_path = str(tmp_path / "tz.db")
    conn = ack_core_exports._connect(db_path)
    conn.execute(
        "CREATE TABLE datasets ("
        " id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT,"
        " contract_json TEXT, workspace_id INTEGER,"
        " current_contract_version_id INTEGER, pattern_blocked INTEGER,"
        " ack_aggregate_cap INTEGER, ack_aggregate_deviation_cap TEXT,"
        " archived_at TEXT)"
    )
    conn.execute(
        "INSERT INTO datasets VALUES (7, 3, 'Weekly', '{}', NULL, NULL,"
        " 0, NULL, NULL, NULL)"
    )
    conn.commit()
    for namespace in (ack_core_exports, acks, store):
        row = namespace._owned_dataset(conn, 7, 3)
        assert row is not None and row["name"] == "Weekly"
        assert namespace._owned_dataset(conn, 7, 4) is None
        assert namespace._owned_dataset(conn, 8, 3) is None
    conn.close()


def test_legacy_and_review_paused_round_trips():
    legacy = {"ceiling": None, "observed_count": None, "rule": "type"}
    guarded = {
        "ceiling": 10,
        "observed_count": 4,
        "rule": "type",
        "deviation_bound": None,
    }
    numeric_unguarded = {
        "ceiling": 10,
        "observed_count": 4,
        "rule": "sum_equals",
        "deviation_bound": None,
    }
    for namespace in (ack_core_exports, acks, store):
        assert namespace.ack_is_legacy(legacy) is True
        assert namespace.ack_is_legacy(guarded) is False
        assert namespace.ack_is_legacy(numeric_unguarded) is True
        paused = dict(legacy, review_deadline_at="2026-01-01T00:00:00")
        assert namespace.ack_review_paused(paused, "2026-01-02T00:00:00")
        assert not namespace.ack_review_paused(paused, "2025-12-31T00:00:00")
        guarded_paused = dict(guarded, review_deadline_at="2026-01-01T00:00:00")
        assert not namespace.ack_review_paused(
            guarded_paused, "2026-01-02T00:00:00"
        )


def test_growth_helper_round_trips():
    for namespace in (ack_core_exports, acks, store):
        assert namespace.ack_ceiling_for(5) == 15
        assert namespace.ack_ceiling_for(20) == 40
        assert namespace.ack_near_ceiling(
            {"ceiling": 10, "last_matched_count": 8}
        )
        assert not namespace.ack_near_ceiling(
            {"ceiling": 10, "last_matched_count": 7}
        )
        assert not namespace.ack_near_ceiling(
            {"ceiling": None, "last_matched_count": 9}
        )
        assert namespace.ack_aggregate_cap_for(7, []) == 7


def test_decimal_helper_round_trips():
    for namespace in (ack_core_exports, acks, store):
        assert namespace._decimal_or_none("1.5") == Decimal("1.5")
        assert namespace._decimal_or_none("abc") is None
        assert namespace._decimal_or_none(None) is None
        assert namespace._decimal_text(Decimal("1.50")) == "1.5"
        assert namespace._decimal_text(Decimal("0")) == "0"
        assert namespace.ack_deviation_bound_for(Decimal("3")) == Decimal("6")
        assert namespace.ack_deviation_bound_for(Decimal("0.25")) == Decimal(
            "1.25"
        )


def test_cadence_basis_round_trip():
    windows = {
        "provisional_days": 14,
        "review_days": 30,
        "interval_days": 7,
        "basis": "history",
    }
    for namespace in (ack_core_exports, acks, store):
        snap = namespace.cadence_basis_snapshot(
            windows, "provisional", now=_fixed_now()
        )
        assert snap["basis"] == "history"
        assert snap["window_days"] == 14
        assert namespace._parse_cadence_basis(json.dumps(snap)) == snap
        assert namespace._parse_cadence_basis(snap) is snap
        assert namespace._parse_cadence_basis("not json") is None
        assert namespace._parse_cadence_basis("") is None


def _fixed_now():
    import datetime

    return datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)


def test_patch_asymmetry_both_directions(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(acks, "MAX_ACK_CEILING", sentinel)
    assert ack_core_exports.MAX_ACK_CEILING == 1_000_000
    assert ack_core.MAX_ACK_CEILING == 1_000_000
    assert store.MAX_ACK_CEILING == 1_000_000
    monkeypatch.setattr(ack_core_exports, "MAX_ACK_NOTE", sentinel)
    assert acks.MAX_ACK_NOTE == 500
    assert store.MAX_ACK_NOTE == 500
    monkeypatch.setattr(store, "ack_is_legacy", sentinel)
    assert acks.ack_is_legacy is ack_core.ack_is_legacy
    assert ack_core_exports.ack_is_legacy is ack_core.ack_is_legacy
