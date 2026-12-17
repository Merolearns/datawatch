"""Track EI store split pins: signing and audit extracted, re-exported."""

import audit
import dbconn
import signing
import store

SIGNING_NAMES = [
    "_EPHEMERAL_SIGNING_SALT",
    "_signing_keys",
    "_signing_keystream",
    "_encrypt_signing_secret",
    "_decrypt_signing_secret",
    "signing_secret_fingerprint",
    "SigningStateChanged",
    "_signing_moment",
    "_ensure_signing_columns",
    "_purge_expired_overlap",
    "_ensure_signing_purge_meta",
    "_record_signing_purge_start",
    "_record_signing_purge_progress",
    "_record_signing_purge_run",
    "purge_expired_signing_overlaps",
    "signing_overlap_counts",
    "signing_overlap_purge_status",
    "_signing_row",
    "set_webhook_signing_secret",
    "get_webhook_signing_secret",
    "get_webhook_signing_secrets",
    "webhook_signing_status",
    "end_webhook_signing_overlap",
    "revoke_webhook_signing_secret",
]


def test_signing_names_reexported_identically():
    for name in SIGNING_NAMES:
        assert getattr(store, name) is getattr(signing, name), name


def test_audit_names_reexported_identically():
    assert store._audit is audit._audit
    assert store._ensure_audit_table is audit._ensure_audit_table
    assert signing._audit is audit._audit


def test_add_column_helper_shared():
    assert store._add_column_if_missing is dbconn.add_column_if_missing
    assert signing._add_column_if_missing is dbconn.add_column_if_missing


def test_signing_round_trip_through_store(tmp_path):
    db = str(tmp_path / "ei.db")
    store.init_db(db)
    user_id = store.create_user(db, "ei-user", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "EI", {"columns": [{"name": "id", "type": "integer"}]})
    raw = "whsec_" + "a" * 32
    store.set_webhook_signing_secret(db, dataset_id, raw, actor_user_id=user_id)
    assert store.get_webhook_signing_secret(db, dataset_id) == raw
    status = store.webhook_signing_status(db, dataset_id)
    assert status["usable"] is True
    store.revoke_webhook_signing_secret(db, dataset_id, actor_user_id=user_id)
    assert store.get_webhook_signing_secret(db, dataset_id) is None


def test_audit_writer_through_store(tmp_path):
    db = str(tmp_path / "ei-audit.db")
    store.init_db(db)
    with store._connect(db) as conn:
        store._audit(conn, "ei_probe", "probe", actor_user_id=None, count=1)
        conn.commit()
    rows = store.list_audit_log(db, event_type="ei_probe")
    assert len(rows) == 1
    assert rows[0]["summary"] == "probe"
