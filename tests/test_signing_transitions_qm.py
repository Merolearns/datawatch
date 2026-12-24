"""Track QM pins: the signing transition writes (ending an
overlap early and revoking a secret) plus the shared signing
state vocabulary live in signing_transitions; signing_writes,
signing, and store re-export the same objects, and the create
and rotate write in signing_writes binds the leaf sentinel and
exception so identity holds across the chain.
"""

import pickle
import subprocess
import sys

import pytest

import audit
import dbconn
import signing
import signing_transitions
import signing_writes
import store

MOVED = (
    "SIGNING_OVERLAP_CHOICES",
    "SigningStateChanged",
    "_SIGNING_ANY",
    "end_webhook_signing_overlap",
    "revoke_webhook_signing_secret",
)

_DDL = """
CREATE TABLE IF NOT EXISTS webhook_signing_secrets (
    dataset_id INTEGER PRIMARY KEY,
    secret_enc TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    previous_secret_enc TEXT,
    previous_fingerprint TEXT,
    overlap_until TEXT
)
"""


def _db(tmp_path):
    path = str(tmp_path / "qm.db")
    with dbconn.connect(path) as conn:
        conn.execute(_DDL)
        audit._ensure_audit_table(conn)
    return path


def _old_path_pickle(module, name):
    return (
        b"\x80\x04\x8c" + bytes([len(module)]) + module.encode()
        + b"\x8c" + bytes([len(name)]) + name.encode() + b"\x93."
    )


def test_moved_names_are_identical_across_the_chain():
    for name in MOVED:
        leaf = getattr(signing_transitions, name)
        assert getattr(signing_writes, name) is leaf
        assert getattr(signing, name) is leaf
    for name in MOVED:
        if name == "_SIGNING_ANY":
            continue
        assert getattr(store, name) is getattr(
            signing_transitions, name)


def test_create_write_binds_the_leaf_vocabulary():
    assert signing_writes.SIGNING_OVERLAP_CHOICES is (
        signing_transitions.SIGNING_OVERLAP_CHOICES)
    assert signing_writes._SIGNING_ANY is (
        signing_transitions._SIGNING_ANY)
    assert signing_writes.SigningStateChanged is (
        signing_transitions.SigningStateChanged)


def test_overlap_choices_unchanged():
    assert signing_transitions.SIGNING_OVERLAP_CHOICES == (
        0, 3600, 86400, 604800)


def test_leaf_imports_standalone():
    result = subprocess.run(
        [sys.executable, "-c", "import signing_transitions"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_moved_functions_pickle_by_leaf_path():
    for name in ("end_webhook_signing_overlap",
                 "revoke_webhook_signing_secret"):
        fn = getattr(signing_transitions, name)
        assert fn.__module__ == "signing_transitions"
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    blob = _old_path_pickle(
        "signing_writes", "revoke_webhook_signing_secret")
    assert pickle.loads(blob) is (
        signing_transitions.revoke_webhook_signing_secret)


def test_end_overlap_and_revoke_round_trip(tmp_path):
    db = _db(tmp_path)
    signing_writes.set_webhook_signing_secret(db, 7, "first-raw")
    signing_writes.set_webhook_signing_secret(
        db, 7, "second-raw", overlap_seconds=86400)
    assert signing_transitions.end_webhook_signing_overlap(db, 7)
    assert not signing_transitions.end_webhook_signing_overlap(
        db, 7)
    assert signing_transitions.revoke_webhook_signing_secret(db, 7)
    assert not signing_transitions.revoke_webhook_signing_secret(
        db, 7)


def test_leaf_refusal_matches_resident_exception(tmp_path):
    db = _db(tmp_path)
    fingerprint = signing_writes.set_webhook_signing_secret(
        db, 9, "raw-value")
    with pytest.raises(signing_transitions.SigningStateChanged):
        signing_transitions.revoke_webhook_signing_secret(
            db, 9, expected_fingerprint="0" * 16)
    with pytest.raises(signing_writes.SigningStateChanged):
        signing_transitions.revoke_webhook_signing_secret(
            db, 9, expected_fingerprint="0" * 16)
    assert signing_transitions.revoke_webhook_signing_secret(
        db, 9, expected_fingerprint=fingerprint)


def test_end_overlap_state_guard(tmp_path):
    db = _db(tmp_path)
    signing_writes.set_webhook_signing_secret(db, 11, "one-raw")
    signing_writes.set_webhook_signing_secret(
        db, 11, "two-raw", overlap_seconds=3600)
    with pytest.raises(signing_transitions.SigningStateChanged):
        signing_transitions.end_webhook_signing_overlap(
            db, 11, expected_overlap_until="2999-01-01T00:00:00")
