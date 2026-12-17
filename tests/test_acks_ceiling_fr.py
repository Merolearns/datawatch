"""Track FR: ack ceiling/deviation/claim extracted to ack_ceiling."""

import subprocess
import sys
from pathlib import Path

import ack_ceiling
import acks
import monitor
import store

NAMES = [
    "raise_acknowledgement_ceiling",
    "raise_acknowledgement_deviation_bound",
    "claim_next_delivery_acknowledgements",
    "consume_next_delivery_acknowledgements",
    "renew_acknowledgement",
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


def _seed(tmp_path, scope="days_30"):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv",
                        source="manual")
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner", scope=scope)
    assert error is None and ack_id
    return db, user_id, dataset_id, ack_id


def test_identity_across_acks_and_store():
    assert len(NAMES) == 5
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_ceiling, name), name
        assert getattr(store, name) is getattr(ack_ceiling, name), name


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_ceiling; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_raise_ceiling_and_renew_round_trip(tmp_path):
    db, user_id, dataset_id, ack_id = _seed(tmp_path)
    ok, error = ack_ceiling.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, 999999, 50)
    assert not ok and error == "Dataset not found."
    ok, error = acks.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, user_id, 50)
    assert ok and error is None
    ok, error = store.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, user_id, 50)
    assert not ok and "already 50" in error
    ok, error = ack_ceiling.renew_acknowledgement(
        db, ack_id, dataset_id, user_id)
    assert ok and error is None


def test_claim_and_consume_next_delivery(tmp_path):
    db, user_id, dataset_id, ack_id = _seed(
        tmp_path, scope="next_delivery")
    assert ack_ceiling.claim_next_delivery_acknowledgements(
        db, []) == []
    claimed = acks.claim_next_delivery_acknowledgements(db, [ack_id])
    assert claimed == [ack_id]
    assert store.claim_next_delivery_acknowledgements(
        db, [ack_id]) == []
    dataset = store.get_dataset(db, dataset_id)
    run_id = monitor.execute_run(
        db, dataset, WARN_ONLY, "orders.csv", source="manual")[0]
    ack_ceiling.consume_next_delivery_acknowledgements(
        db, claimed, run_id)
    rows = store.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert rows[0]["consumed_run_id"] == run_id
