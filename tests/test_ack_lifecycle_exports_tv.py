"""Track TV pins: the acks facade lifecycle group (track FN)
lives in ack_lifecycle_exports.py, binding the identical
objects from ack_lifecycle. Identity must hold at every hop:
leaf is canonical is acks is store.
"""

import os
import pickle
import subprocess
import sys

import ack_lifecycle
import ack_lifecycle_exports as leaf
import acks
import store

NAMES = [
    "_record_snapshot_history",
    "_provisional_ack",
    "backfill_legacy_acknowledgements",
    "confirm_backfill_acknowledgement",
    "adjust_backfill_acknowledgement",
    "rollback_backfill_acknowledgement",
    "provisional_backfills_expiring",
    "confirm_expired_provisional_backfills",
    "set_ack_review_deadline",
    "mark_ack_review_alerted",
    "snooze_ack_review_deadline",
    "clear_ack_review_deadline",
    "set_dataset_archived",
    "ack_review_queue",
    "near_ceiling_acknowledgements",
    "upcoming_ack_expiries",
    "latest_warning_groups",
]

CANONICAL_HOMES = {
    "_record_snapshot_history": "ack_review_deadline",
    "_provisional_ack": "ack_provisional_confirm",
    "backfill_legacy_acknowledgements": "ack_backfill",
    "confirm_backfill_acknowledgement": "ack_provisional_confirm",
    "adjust_backfill_acknowledgement": "ack_provisional",
    "rollback_backfill_acknowledgement": "ack_provisional",
    "provisional_backfills_expiring": "ack_provisional_expiry",
    "confirm_expired_provisional_backfills": "ack_provisional_expiry",
    "set_ack_review_deadline": "ack_review_deadline",
    "mark_ack_review_alerted": "ack_review_deadline",
    "snooze_ack_review_deadline": "ack_review",
    "clear_ack_review_deadline": "ack_review_deadline",
    "set_dataset_archived": "ack_archive",
    "ack_review_queue": "ack_queues",
    "near_ceiling_acknowledgements": "ack_queues",
    "upcoming_ack_expiries": "ack_queues",
    "latest_warning_groups": "ack_latest_groups",
}

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_leaf_binds_ack_lifecycle_objects():
    for name in NAMES:
        assert getattr(leaf, name) is getattr(ack_lifecycle, name)


def test_identity_chain_leaf_acks_store():
    for name in NAMES:
        assert getattr(leaf, name) is getattr(acks, name)
        assert getattr(acks, name) is getattr(store, name)


def test_canonical_module_homes():
    for name, home in CANONICAL_HOMES.items():
        assert getattr(leaf, name).__module__ == home


def test_leaf_imports_only_ack_lifecycle():
    code = (
        "import sys\n"
        "import ack_lifecycle_exports\n"
        "assert 'acks' not in sys.modules, 'acks loaded'\n"
        "assert 'store' not in sys.modules, 'store loaded'\n"
        "assert 'ack_lifecycle' in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_canonical_path_protocol2():
    fn = ack_lifecycle.backfill_legacy_acknowledgements
    restored = pickle.loads(pickle.dumps(fn, protocol=2))
    assert restored is fn


def test_pickle_by_leaf_path_protocol2():
    fn = leaf.ack_review_queue
    restored = pickle.loads(pickle.dumps(fn, protocol=2))
    assert restored is fn
    assert restored.__module__ == "ack_queues"


def test_pickle_by_acks_and_store_paths_protocol2():
    for holder in (acks, store):
        fn = holder.set_dataset_archived
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is leaf.set_dataset_archived


def _fresh_db(tmp_path):
    db_path = str(tmp_path / "tv.db")
    store.init_db(db_path)
    return db_path


def test_review_queue_round_trip_empty(tmp_path):
    db_path = _fresh_db(tmp_path)
    expected = store.ack_review_queue(db_path, 1)
    assert expected == {}
    assert leaf.ack_review_queue(db_path, 1) == expected
    assert acks.ack_review_queue(db_path, 1) == expected


def test_near_ceiling_and_upcoming_round_trip_empty(tmp_path):
    db_path = _fresh_db(tmp_path)
    assert store.near_ceiling_acknowledgements(db_path, 1) == {}
    assert leaf.near_ceiling_acknowledgements(db_path, 1) == {}
    assert store.upcoming_ack_expiries(db_path, 1) == {}
    assert leaf.upcoming_ack_expiries(db_path, 1) == {}


def test_provisional_expiring_round_trip_empty(tmp_path):
    db_path = _fresh_db(tmp_path)
    assert store.provisional_backfills_expiring(db_path) == []
    assert leaf.provisional_backfills_expiring(db_path) == []


def test_archive_missing_dataset_refusal_round_trip(tmp_path):
    db_path = _fresh_db(tmp_path)
    expected = (False, "Dataset not found.")
    assert store.set_dataset_archived(db_path, 999, 1, True) == expected
    assert leaf.set_dataset_archived(db_path, 999, 1, True) == expected
    assert acks.set_dataset_archived(db_path, 999, 1, True) == expected


def test_latest_warning_groups_round_trip_empty(tmp_path):
    db_path = _fresh_db(tmp_path)
    expected = (None, [], False)
    assert store.latest_warning_groups(db_path, 999) == expected
    assert leaf.latest_warning_groups(db_path, 999) == expected


def test_patch_on_acks_does_not_rebind_leaf_or_store(monkeypatch):
    sentinel = object()
    original = leaf.ack_review_queue
    monkeypatch.setattr(acks, "ack_review_queue", sentinel)
    assert acks.ack_review_queue is sentinel
    assert leaf.ack_review_queue is original
    assert store.ack_review_queue is original


def test_patch_on_leaf_does_not_rebind_acks_or_store(monkeypatch):
    sentinel = object()
    original = acks.set_dataset_archived
    monkeypatch.setattr(leaf, "set_dataset_archived", sentinel)
    assert leaf.set_dataset_archived is sentinel
    assert acks.set_dataset_archived is original
    assert store.set_dataset_archived is original
