"""Track KI signing split pins: reads extracted, re-exported."""

import subprocess
import sys

import signing
import signing_read
import store

READ_NAMES = [
    "_SIGNING_TABLE_MISSING",
    "_signing_row",
    "get_webhook_signing_secret",
    "get_webhook_signing_secrets",
    "webhook_signing_status",
]


def test_read_names_reexported_identically():
    for name in READ_NAMES:
        assert getattr(signing, name) is getattr(
            signing_read, name), name
    for name in READ_NAMES[1:]:
        assert getattr(store, name) is getattr(
            signing_read, name), name


def test_leaf_imports_without_signing_or_store():
    code = (
        "import sys; import signing_read; "
        "assert 'signing' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def _dataset(db):
    store.init_db(db)
    user_id = store.create_user(db, "ki-user", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "KI",
        {"columns": [{"name": "id", "type": "integer"}]})
    return user_id, dataset_id


def test_read_round_trip(tmp_path):
    db = str(tmp_path / "ki.db")
    user_id, dataset_id = _dataset(db)
    assert signing_read.get_webhook_signing_secret(
        db, dataset_id) is None
    assert signing_read.webhook_signing_status(
        db, dataset_id) is None
    raw = "whsec_" + "b" * 32
    signing.set_webhook_signing_secret(
        db, dataset_id, raw, actor_user_id=user_id)
    assert signing_read.get_webhook_signing_secret(
        db, dataset_id) == raw
    assert signing_read.get_webhook_signing_secrets(
        db, dataset_id) == [raw]
    status = signing_read.webhook_signing_status(
        db, dataset_id)
    assert status["usable"] is True
    assert status["overlap_active"] is False


def test_overlap_read_round_trip(tmp_path):
    db = str(tmp_path / "ki-overlap.db")
    user_id, dataset_id = _dataset(db)
    first = "whsec_" + "c" * 32
    second = "whsec_" + "d" * 32
    signing.set_webhook_signing_secret(
        db, dataset_id, first, actor_user_id=user_id)
    signing.set_webhook_signing_secret(
        db, dataset_id, second, actor_user_id=user_id,
        overlap_seconds=3600)
    assert signing_read.get_webhook_signing_secrets(
        db, dataset_id) == [second, first]
    status = signing_read.webhook_signing_status(
        db, dataset_id)
    assert status["overlap_active"] is True
    assert status["previous_fingerprint"] is not None
    signing.end_webhook_signing_overlap(
        db, dataset_id, actor_user_id=user_id)
    assert signing_read.get_webhook_signing_secrets(
        db, dataset_id) == [second]
