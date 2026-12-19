"""Track LY: next-delivery claim/consume extracted to
ack_next_delivery."""

import pickle
import subprocess
import sys
from pathlib import Path

import ack_ceiling
import ack_next_delivery
import acks
import monitor
import store

NAMES = [
    "claim_next_delivery_acknowledgements",
    "consume_next_delivery_acknowledgements",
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


def _seed(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv",
                        source="manual")
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner", scope="next_delivery")
    assert error is None and ack_id
    return db, user_id, dataset_id, ack_id


def test_identity_across_leaf_ceiling_acks_and_store():
    assert len(NAMES) == 2
    for name in NAMES:
        leaf = getattr(ack_next_delivery, name)
        assert getattr(ack_ceiling, name) is leaf, name
        assert getattr(acks, name) is leaf, name
        assert getattr(store, name) is leaf, name


def test_leaf_imports_without_ceiling_acks_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_next_delivery; "
        "assert 'ack_ceiling' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_claim_and_consume_round_trip(tmp_path):
    db, user_id, dataset_id, ack_id = _seed(tmp_path)
    assert ack_next_delivery.claim_next_delivery_acknowledgements(
        db, []) == []
    claimed = ack_next_delivery.claim_next_delivery_acknowledgements(
        db, [ack_id])
    assert claimed == [ack_id]
    # A second delivery loses the claim and gets no benefit.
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
    # Consuming again is a no-op for the same run attachment.
    ack_next_delivery.consume_next_delivery_acknowledgements(
        db, claimed, run_id)
    rows = store.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert rows[0]["consumed_run_id"] == run_id


def test_pickle_resolves_to_leaf_function():
    for name in NAMES:
        fn = getattr(ack_ceiling, name)
        assert pickle.loads(pickle.dumps(fn)) is getattr(
            ack_next_delivery, name), name
