"""Track FP: ack create/list/revoke extracted to ack_create."""

import subprocess
import sys
from pathlib import Path

import ack_create
import acks
import monitor
import store

NAMES = [
    "_cross_rule_attributed_columns",
    "_warning_group_is_acknowledgeable",
    "create_warning_acknowledgement",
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


def test_identity_across_acks_and_store():
    assert len(NAMES) == 5
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_create, name), name
        assert getattr(store, name) is getattr(ack_create, name), name


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_create; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_create_list_revoke_round_trip(tmp_path):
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
    rows = acks.list_warning_acknowledgements(db, dataset_id, user_id)
    assert [row["id"] for row in rows] == [ack_id]
    assert not store.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, 999999)
    assert ack_create.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, user_id)
    assert not acks.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, user_id)


def test_create_refuses_unobserved_warning(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    ack_id, error = acks.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner")
    assert ack_id is None and error
    assert store.list_warning_acknowledgements(
        db, dataset_id, user_id) == []
