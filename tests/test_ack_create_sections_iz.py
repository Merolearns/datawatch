"""Track IZ: creation section helpers in ack_create_sections."""

import subprocess
import sys
from pathlib import Path

import ack_core
import ack_create
import ack_create_sections
import monitor
import store

NAMES = [
    "_validate_ack_request",
    "_bind_ack_rule",
    "_observed_ack_volume",
    "_ack_deviation_bounds",
    "_ack_overlap_error",
]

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
}
WARN_ONLY = "order_id,channel,amount\n1,partner,10\n2,web,5\n"


def test_identity_across_modules():
    assert len(NAMES) == 5
    for name in NAMES:
        assert getattr(ack_create, name) is getattr(
            ack_create_sections, name), name
    assert ack_create_sections.ACK_SCOPES is ack_core.ACK_SCOPES
    assert (
        ack_create_sections.MAX_ACTIVE_ACKNOWLEDGEMENTS
        == ack_core.MAX_ACTIVE_ACKNOWLEDGEMENTS
    )


def test_leaf_imports_without_ack_create():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_create_sections; "
        "assert 'ack_create' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_validate_and_bind_round_trip():
    validate = ack_create_sections._validate_ack_request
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
        "channel", "allowed", None, None, None,
        "until_contract_change", "5")[2]
    bind = ack_create_sections._bind_ack_rule
    fingerprint, error = bind(
        CONTRACT, "channel", "allowed", "partner", None, None)
    assert (fingerprint, error) == (None, None)
    assert bind(
        CONTRACT, "amount", "allowed", None, None, None)[1]


def test_create_overlap_and_unobserved_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    ack_id, error = ack_create.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner")
    assert ack_id is None and error
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv",
                        source="manual")
    ack_id, error = ack_create.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner")
    assert error is None and ack_id
    again_id, error = ack_create.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner")
    assert again_id is None
    assert error == "That warning is already acknowledged."
    rows = store.list_warning_acknowledgements(db, dataset_id, user_id)
    assert [row["id"] for row in rows] == [ack_id]
