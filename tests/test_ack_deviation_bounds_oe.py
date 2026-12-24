"""Track OE pins: the deviation bound computation lives in
ack_deviation_bounds and is re-exported identically through
ack_create_sections and ack_create."""

import pickle
import sqlite3
import subprocess
import sys
from decimal import Decimal

import ack_create
import ack_create_sections
import ack_deviation_bounds
from ack_deviation_bounds import _ack_deviation_bounds


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE violations ("
        " run_id INTEGER, rule TEXT, severity TEXT,"
        " column_name TEXT, group_by TEXT, group_value TEXT,"
        " value TEXT, rule_fingerprint TEXT, deviation TEXT)"
    )
    return conn


def _violation(conn, **kw):
    row = {
        "run_id": 7, "rule": "sum_equals",
        "severity": "warning", "column_name": "total",
        "group_by": None, "group_value": None, "value": None,
        "rule_fingerprint": None, "deviation": None,
    }
    row.update(kw)
    conn.execute(
        "INSERT INTO violations VALUES"
        " (:run_id, :rule, :severity, :column_name,"
        " :group_by, :group_value, :value,"
        " :rule_fingerprint, :deviation)",
        row,
    )


def test_identity_across_chain():
    assert (
        ack_deviation_bounds._ack_deviation_bounds
        is ack_create_sections._ack_deviation_bounds
        is ack_create._ack_deviation_bounds
    )
    assert (
        ack_deviation_bounds.NUMERIC_AGGREGATE_RULES
        is ack_create_sections.NUMERIC_AGGREGATE_RULES
    )


def test_leaf_isolation():
    code = (
        "import sys; import ack_deviation_bounds;"
        " bad = [m for m in ('ack_create_sections',"
        " 'ack_create', 'acks', 'store')"
        " if m in sys.modules];"
        " sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path():
    payload = pickle.dumps(_ack_deviation_bounds)
    assert b"ack_deviation_bounds" in payload
    assert pickle.loads(payload) is _ack_deviation_bounds
    old = (
        b"cack_create_sections\n_ack_deviation_bounds\n."
    )
    assert pickle.loads(old) is _ack_deviation_bounds


def test_non_numeric_rule_returns_nones():
    conn = _conn()
    result = _ack_deviation_bounds(
        conn, 7, "total", "not_empty", None, None,
    )
    assert result == (None, None, None)


def test_whole_rule_deviation_round_trip():
    conn = _conn()
    _violation(conn, deviation="-4")
    _violation(conn, deviation="1.5")
    _violation(conn, deviation=None)
    _violation(conn, severity="error", deviation="99")
    _violation(conn, rule="balance", deviation="99")
    observed, bound, by_group = _ack_deviation_bounds(
        conn, 7, "total", "sum_equals", None, None,
    )
    assert observed == Decimal("-4")
    assert bound == Decimal("8")
    assert by_group is None


def test_group_deviation_round_trip():
    conn = _conn()
    _violation(
        conn, group_by="total", group_value="north",
        deviation="3",
    )
    _violation(
        conn, group_by="total", group_value="south",
        deviation="50",
    )
    observed, bound, by_group = _ack_deviation_bounds(
        conn, 7, "total", "sum_equals", "north", None,
    )
    assert observed == Decimal("3")
    assert bound == Decimal("6")
    assert by_group is None


def test_group_sum_per_group_bounds_round_trip():
    conn = _conn()
    _violation(
        conn, rule="group_sum_equals", column_name="amount",
        group_value="north", deviation="2",
    )
    _violation(
        conn, rule="group_sum_equals", column_name="subtotal",
        group_value="north", deviation="-5",
    )
    _violation(
        conn, rule="group_sum_equals", column_name="amount",
        group_value="south", deviation=None,
    )
    observed, bound, by_group = _ack_deviation_bounds(
        conn, 7, "amount", "group_sum_equals", None, None,
    )
    assert observed == Decimal("-5")
    assert bound == Decimal("10")
    assert by_group == {
        "north": (Decimal("-5"), Decimal("10")),
        "south": (Decimal("0"), Decimal("1")),
    }
