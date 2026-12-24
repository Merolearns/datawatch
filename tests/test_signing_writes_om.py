"""Track OM pins: signing secret writes and transitions
live in signing_writes; signing and store re-export the
identical objects, and write behavior is unchanged."""

import hashlib
import hmac
import pickle
import subprocess
import sys

import pytest

import signing
import signing_writes
import store
from signing_crypto import signing_secret_fingerprint
from signing_read import (
    get_webhook_signing_secret,
    get_webhook_signing_secrets,
)

MOVED = (
    "set_webhook_signing_secret",
    "end_webhook_signing_overlap",
    "revoke_webhook_signing_secret",
    "SigningStateChanged",
    "SIGNING_OVERLAP_CHOICES",
)


def test_moved_names_identical_across_chain():
    for name in MOVED:
        leaf = getattr(signing_writes, name)
        assert getattr(signing, name) is leaf
        assert getattr(store, name) is leaf
    assert signing._SIGNING_ANY is signing_writes._SIGNING_ANY


def test_overlap_choices_value():
    assert signing_writes.SIGNING_OVERLAP_CHOICES == (
        0, 3600, 86400, 604800)


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import signing_writes\n"
        "assert 'signing' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True)


def test_pickle_by_leaf_path_and_old_path():
    for name in MOVED[:3]:
        fn = getattr(signing_writes, name)
        assert pickle.loads(pickle.dumps(fn)) is fn
        old = ("csigning\n" + name + "\n.").encode("ascii")
        assert pickle.loads(old) is fn


def _db(tmp_path):
    db = str(tmp_path / "om.db")
    store.init_db(db)
    return db


def test_create_and_sign_verify_round_trip(tmp_path):
    db = _db(tmp_path)
    raw = "whsec_om_round_trip_value"
    fingerprint = signing_writes.set_webhook_signing_secret(
        db, 7, raw)
    assert fingerprint == signing_secret_fingerprint(raw)
    recovered = get_webhook_signing_secret(db, 7)
    assert recovered == raw
    payload = b'{"event":"delivery"}'
    signature = hmac.new(
        recovered.encode("utf-8"), payload,
        hashlib.sha256).hexdigest()
    assert hmac.compare_digest(
        signature,
        hmac.new(raw.encode("utf-8"), payload,
                 hashlib.sha256).hexdigest())
    assert not hmac.compare_digest(
        signature,
        hmac.new(b"wrong-secret", payload,
                 hashlib.sha256).hexdigest())


def test_secret_stored_encrypted(tmp_path):
    import dbconn
    db = _db(tmp_path)
    raw = "whsec_om_encrypted_value"
    signing_writes.set_webhook_signing_secret(db, 3, raw)
    with dbconn.connect(db) as conn:
        row = conn.execute(
            "SELECT secret_enc FROM webhook_signing_secrets"
            " WHERE dataset_id = 3").fetchone()
    assert row is not None
    assert raw not in row["secret_enc"]


def test_rotation_overlap_dual_signing_then_end(tmp_path):
    db = _db(tmp_path)
    signing_writes.set_webhook_signing_secret(db, 5, "old-raw")
    signing_writes.set_webhook_signing_secret(
        db, 5, "new-raw", overlap_seconds=3600)
    assert get_webhook_signing_secrets(db, 5) == [
        "new-raw", "old-raw"]
    assert signing_writes.end_webhook_signing_overlap(db, 5)
    assert get_webhook_signing_secrets(db, 5) == ["new-raw"]
    assert not signing_writes.end_webhook_signing_overlap(db, 5)


def test_expected_fingerprint_guard(tmp_path):
    db = _db(tmp_path)
    fingerprint = signing_writes.set_webhook_signing_secret(
        db, 9, "guarded-raw")
    with pytest.raises(signing_writes.SigningStateChanged):
        signing_writes.set_webhook_signing_secret(
            db, 9, "other-raw", expected_fingerprint="nope")
    with pytest.raises(signing_writes.SigningStateChanged):
        signing_writes.revoke_webhook_signing_secret(
            db, 9, expected_fingerprint="nope")
    assert get_webhook_signing_secret(db, 9) == "guarded-raw"
    assert signing_writes.revoke_webhook_signing_secret(
        db, 9, expected_fingerprint=fingerprint)


def test_unsupported_overlap_refused(tmp_path):
    db = _db(tmp_path)
    with pytest.raises(ValueError):
        signing_writes.set_webhook_signing_secret(
            db, 4, "raw", overlap_seconds=123)


def test_revoke_round_trip(tmp_path):
    db = _db(tmp_path)
    signing_writes.set_webhook_signing_secret(db, 6, "raw")
    assert signing_writes.revoke_webhook_signing_secret(db, 6)
    assert get_webhook_signing_secret(db, 6) is None
    assert not signing_writes.revoke_webhook_signing_secret(db, 6)
