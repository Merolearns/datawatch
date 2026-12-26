"""Track TN pins: the ceiling/deviation/claim/renewal binding
group of the acks facade lives in ack_ceiling_exports.py.

acks re-exports the five names from the leaf, the leaf binds
the identical objects ack_ceiling holds, and store keeps
resolving them through acks. The bodies stay in their
canonical modules: ack_ceiling (ceiling and deviation-bound
raises), ack_next_delivery (claim/consume), ack_renewal
(renewal).
"""

import os
import pickle
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import ack_ceiling
import ack_ceiling_exports
import ack_next_delivery
import ack_renewal
import acks
import store

NAMES = (
    "raise_acknowledgement_ceiling",
    "raise_acknowledgement_deviation_bound",
    "claim_next_delivery_acknowledgements",
    "consume_next_delivery_acknowledgements",
    "renew_acknowledgement",
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_leaf_binds_ack_ceiling_objects():
    for name in NAMES:
        assert getattr(ack_ceiling_exports, name) is getattr(
            ack_ceiling, name
        )


def test_acks_reexports_leaf_objects():
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_ceiling_exports, name)


def test_store_reexports_acks_objects():
    for name in NAMES:
        assert getattr(store, name) is getattr(acks, name)


def test_canonical_module_homes():
    assert (
        ack_ceiling_exports.claim_next_delivery_acknowledgements
        is ack_next_delivery.claim_next_delivery_acknowledgements
    )
    assert (
        ack_ceiling_exports.consume_next_delivery_acknowledgements
        is ack_next_delivery.consume_next_delivery_acknowledgements
    )
    assert (
        ack_ceiling_exports.renew_acknowledgement
        is ack_renewal.renew_acknowledgement
    )
    assert (
        ack_ceiling_exports.raise_acknowledgement_ceiling.__module__
        == "ack_ceiling"
    )
    assert (
        ack_ceiling_exports.raise_acknowledgement_deviation_bound.__module__
        == "ack_ceiling"
    )
    assert (
        ack_ceiling_exports.claim_next_delivery_acknowledgements.__module__
        == "ack_next_delivery"
    )
    assert (
        ack_ceiling_exports.renew_acknowledgement.__module__ == "ack_renewal"
    )


def test_leaf_import_isolated():
    code = (
        "import sys; import ack_ceiling_exports; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_canonical_path_round_trip():
    for name in NAMES:
        fn = getattr(ack_ceiling_exports, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def test_pickle_leaf_path_round_trip():
    for name in NAMES:
        fn = getattr(ack_ceiling_exports, name)
        original_module = fn.__module__
        fn.__module__ = "ack_ceiling_exports"
        try:
            blob = pickle.dumps(fn, protocol=2)
        finally:
            fn.__module__ = original_module
        assert pickle.loads(blob) is fn


def _make_db(tmp_path):
    db = str(tmp_path / "tn.db")
    store.init_db(db)
    user_id = store.create_user(db, "tnuser", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "TN", {"columns": [{"name": "amount", "type": "number"}]}
    )
    conn = sqlite3.connect(db)
    version_id = conn.execute(
        "SELECT current_contract_version_id FROM datasets WHERE id = ?",
        (dataset_id,),
    ).fetchone()[0]
    conn.close()
    return db, user_id, dataset_id, version_id


def _insert_ack(db, dataset_id, version_id, user_id, rule, scope,
                expires_at=None):
    conn = sqlite3.connect(db)
    cur = conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, contract_version_id, column_name, rule, scope,"
        " expires_at, created_by_user_id, created_at)"
        " VALUES (?, ?, 'amount', ?, ?, ?, ?,"
        " '2026-01-01T00:00:00+00:00')",
        (dataset_id, version_id, rule, scope, expires_at, user_id),
    )
    ack_id = cur.lastrowid
    conn.commit()
    conn.close()
    return ack_id


def test_claim_consume_round_trip_via_acks(tmp_path):
    db, user_id, dataset_id, version_id = _make_db(tmp_path)
    ack_id = _insert_ack(
        db, dataset_id, version_id, user_id, "some_rule", "next_delivery"
    )
    claimed = acks.claim_next_delivery_acknowledgements(db, [ack_id])
    assert claimed == [ack_id]
    assert acks.claim_next_delivery_acknowledgements(db, [ack_id]) == []
    acks.consume_next_delivery_acknowledgements(db, [ack_id], 4242)
    conn = sqlite3.connect(db)
    run_id = conn.execute(
        "SELECT consumed_run_id FROM warning_acknowledgements WHERE id = ?",
        (ack_id,),
    ).fetchone()[0]
    conn.close()
    assert run_id == 4242


def test_raise_ceiling_via_acks(tmp_path):
    db, user_id, dataset_id, version_id = _make_db(tmp_path)
    ack_id = _insert_ack(
        db, dataset_id, version_id, user_id, "other_rule",
        "until_contract_change",
    )
    assert acks.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, user_id, 10
    ) == (True, None)
    conn = sqlite3.connect(db)
    ceiling = conn.execute(
        "SELECT ceiling FROM warning_acknowledgements WHERE id = ?",
        (ack_id,),
    ).fetchone()[0]
    conn.close()
    assert ceiling == 10
    assert acks.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, user_id, 0
    ) == (
        False,
        "The ceiling must be a whole number between 1 and 1,000,000.",
    )


def test_raise_deviation_bound_refusal_via_acks(tmp_path):
    db, user_id, dataset_id, version_id = _make_db(tmp_path)
    ack_id = _insert_ack(
        db, dataset_id, version_id, user_id, "other_rule",
        "until_contract_change",
    )
    assert acks.raise_acknowledgement_deviation_bound(
        db, ack_id, dataset_id, user_id, "5"
    ) == (False, "That acknowledgement has no deviation bound to raise.")


def test_renew_days_30_via_acks(tmp_path):
    db, user_id, dataset_id, version_id = _make_db(tmp_path)
    old_expiry = datetime.now(timezone.utc) + timedelta(days=5)
    ack_id = _insert_ack(
        db, dataset_id, version_id, user_id, "other_rule", "days_30",
        expires_at=old_expiry.isoformat(),
    )
    assert acks.renew_acknowledgement(
        db, ack_id, dataset_id, user_id
    ) == (True, None)
    conn = sqlite3.connect(db)
    new_expiry = conn.execute(
        "SELECT expires_at FROM warning_acknowledgements WHERE id = ?",
        (ack_id,),
    ).fetchone()[0]
    conn.close()
    assert datetime.fromisoformat(new_expiry) > old_expiry
    assert acks.renew_acknowledgement(
        db, ack_id, dataset_id, 99999
    ) == (False, "Dataset not found.")


def test_renew_wrong_scope_refusal_via_store(tmp_path):
    db, user_id, dataset_id, version_id = _make_db(tmp_path)
    ack_id = _insert_ack(
        db, dataset_id, version_id, user_id, "other_rule",
        "until_contract_change",
    )
    assert store.renew_acknowledgement(
        db, ack_id, dataset_id, user_id
    ) == (
        False,
        "Only 30-day acknowledgements can be renewed. "
        "Revoke and acknowledge again to change the scope.",
    )


def test_patch_leaf_does_not_rebind_acks_or_store(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        ack_ceiling_exports, "raise_acknowledgement_ceiling", sentinel
    )
    assert acks.raise_acknowledgement_ceiling is (
        ack_ceiling.raise_acknowledgement_ceiling
    )
    assert store.raise_acknowledgement_ceiling is (
        ack_ceiling.raise_acknowledgement_ceiling
    )


def test_patch_acks_does_not_rebind_leaf_or_store(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(acks, "renew_acknowledgement", sentinel)
    assert ack_ceiling_exports.renew_acknowledgement is (
        ack_renewal.renew_acknowledgement
    )
    assert store.renew_acknowledgement is ack_renewal.renew_acknowledgement
