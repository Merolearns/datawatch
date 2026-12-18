"""Track JE: ack matcher section helpers extracted."""

import subprocess
import sys
from decimal import Decimal

import ack_matcher
import ack_matcher_sections as leaf
import acks


def test_identity():
    for name in (
        "_ack_entry", "_deviation_fired", "_slot_queue",
        "_split_cap",
    ):
        assert getattr(ack_matcher, name) is getattr(leaf, name)
    assert (
        acks.warning_acknowledgement_matcher
        is ack_matcher.warning_acknowledgement_matcher
    )


def test_leaf_import_without_matcher():
    code = (
        "import sys; import ack_matcher_sections; "
        "assert 'ack_matcher' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True,
    )


def _ack(**over):
    base = {
        "id": 1, "column_name": "total", "rule": "sum_equals",
        "value": None, "group_value": None,
        "rule_fingerprint": None, "ceiling": 5,
        "observed_count": 3, "deviation_bound": "10",
        "observed_deviation": "4",
        "deviation_bounds_by_group": None,
        "materiality_percent": None, "provisional": 0,
        "last_refill_at": None, "created_at": "2026-12-01",
    }
    base.update(over)
    return base


def test_entry_and_deviation_round_trip():
    entry = leaf._ack_entry(_ack())
    assert entry["column"] == "total"
    assert entry["legacy"] is False
    assert entry["matched"] == 0
    assert not leaf._deviation_fired(entry, None, "8", None)
    assert leaf._deviation_fired(entry, None, "11", None)
    assert leaf._deviation_fired(entry, None, "-8", None)
    assert leaf._deviation_fired(entry, None, None, None)
    whole = leaf._ack_entry(_ack(column_name=""))
    assert whole["column"] is None


def test_split_and_slot_queue_round_trip():
    shares = leaf._split_cap(10, {1: 1, 2: 3})
    assert shares == {1: 3, 2: 7} or sum(shares.values()) == 10
    assert leaf._split_cap(0, {1: 5}) == {1: 0}
    info = {
        1: {
            "column": "total", "rule": "sum_equals",
            "refill_credited_at": "2026-12-10",
            "ack_created_at": "2026-12-01",
        },
        2: {
            "column": "qty", "rule": "sum_equals",
            "refill_credited_at": "",
            "ack_created_at": "2026-12-05",
        },
    }
    times, credited = leaf._slot_queue(info, None)
    assert times[("total", "sum_equals")] == "2026-12-10"
    assert credited[("total", "sum_equals")] is True
    # Sleeper floor: never-credited queues at cycle start.
    assert times[("qty", "sum_equals")] == "2026-12-10"
    matcher = ack_matcher.warning_acknowledgement_matcher(
        [_ack()], aggregate_cap=10,
        aggregate_deviation_cap=Decimal("100"),
    )
    assert matcher("total", "sum_equals", None, deviation="8")
    assert matcher.finalize() == ([], [])
