"""Track HT: ack list/revoke extracted to ack_list_revoke."""

import subprocess
import sys
from pathlib import Path

import ack_create
import ack_list_revoke
import acks
import monitor
import store

NAMES = [
    "list_warning_acknowledgements",
    "revoke_warning_acknowledgement",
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
    assert len(NAMES) == 2
    for name in NAMES:
        assert getattr(ack_create, name) is getattr(
            ack_list_revoke, name), name
        assert getattr(acks, name) is getattr(
            ack_list_revoke, name), name
        assert getattr(store, name) is getattr(
            ack_list_revoke, name), name


def test_leaf_imports_without_create():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_list_revoke; "
        "assert 'ack_create' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def _seeded_ack(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv",
                        source="manual")
    ack_id, error = ack_create.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner")
    assert error is None and ack_id
    return db, dataset_id, user_id, ack_id


def test_list_round_trip(tmp_path):
    db, dataset_id, user_id, ack_id = _seeded_ack(tmp_path)
    rows = ack_list_revoke.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert [row["id"] for row in rows] == [ack_id]
    assert rows[0]["status"] == "active"
    assert rows[0]["active"]
    assert ack_list_revoke.list_warning_acknowledgements(
        db, dataset_id, 999999) is None


def test_revoke_round_trip(tmp_path):
    db, dataset_id, user_id, ack_id = _seeded_ack(tmp_path)
    assert not ack_list_revoke.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, 999999)
    assert ack_list_revoke.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, user_id)
    assert not ack_list_revoke.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, user_id)
    rows = ack_list_revoke.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert rows[0]["status"] == "revoked"
    assert not rows[0]["active"]
