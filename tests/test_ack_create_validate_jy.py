"""Track JY: request validation in ack_create_validate."""

import subprocess
import sys
from pathlib import Path

import ack_core
import ack_create
import ack_create_sections
import ack_create_validate

NAMES = ["_validate_ack_request", "_bind_ack_rule"]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel",
            "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
        {"name": "amount", "type": "number", "required": True,
         "min": 0},
    ],
    "cross_rules": [
        {
            "kind": "group_sum_equals",
            "severity": "warning",
            "group_by": "channel",
            "column": "amount",
            "expected": "10",
        },
    ],
}


def test_identity_across_modules():
    assert len(NAMES) == 2
    for name in NAMES:
        leaf = getattr(ack_create_validate, name)
        assert getattr(ack_create_sections, name) is leaf, name
        assert getattr(ack_create, name) is leaf, name
    assert ack_create_validate.ACK_SCOPES is ack_core.ACK_SCOPES
    assert (
        ack_create_validate.NUMERIC_AGGREGATE_RULES
        is ack_core.NUMERIC_AGGREGATE_RULES
    )


def test_leaf_imports_without_resident():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_create_validate; "
        "assert 'ack_create_sections' not in sys.modules; "
        "assert 'ack_create' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_validate_round_trip():
    validate = ack_create_validate._validate_ack_request
    note, materiality, error = validate(
        "channel", "allowed", "partner", None, "  ok  ",
        "until_contract_change", None)
    assert (note, materiality, error) == ("ok", None, None)
    assert validate(
        "channel", "allowed", None, None, None, "forever",
        None)[2]
    assert validate(
        "channel", "allowed", None, "g1", None,
        "until_contract_change", None)[2]
    assert validate(
        "channel", "group_sum_equals", None, "web", None,
        "until_contract_change", "5")[1] is not None
    assert validate(
        "channel", "allowed", None, None, None,
        "until_contract_change", "5")[2]
    assert validate(
        "", "row_count_band", None, None, None,
        "until_contract_change", None)[2] is None


def test_bind_round_trip():
    bind = ack_create_validate._bind_ack_rule
    fingerprint, error = bind(
        CONTRACT, "channel", "allowed", "partner", None, None)
    assert (fingerprint, error) == (None, None)
    assert bind(
        CONTRACT, "amount", "allowed", None, None, None)[1]
    fingerprint, error = bind(
        CONTRACT, "channel", "group_sum_equals", None, "web",
        None)
    assert error is None and fingerprint
    assert bind(
        CONTRACT, "channel", "group_sum_equals", None, "web",
        "bogus")[1]
    assert bind(
        CONTRACT, "channel", "group_sum_equals", "x", "web",
        fingerprint)[1]
