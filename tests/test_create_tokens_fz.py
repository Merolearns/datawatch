"""Track FZ pins: create tokens in their own leaf.

The create-token machinery moved verbatim from
secret_tokens.py into create_tokens.py. secret_tokens and
store re-export every moved name identically, constants
included, so callers are unchanged. create_tokens is
canonical for patching moved names.
"""

import subprocess
import sys

import create_tokens
import secret_tokens
import store

MOVED_NAMES = [
    "CREATE_TOKEN_MAX_AGE", "INVALID_CREATE_TOKEN_LIMIT",
    "INVALID_CREATE_TOKEN_WINDOW", "DEFAULT_KEY_ID",
    "DEFAULT_PREVIOUS_KEY_ID", "LEGACY_FINGERPRINT_SUNSET",
    "LEGACY_TOKEN_SUNSET", "valid_key_id_format",
    "_valid_key_id", "_secret_ring", "legacy_token_accepted",
    "legacy_fingerprint_accepted", "_create_token_sig",
    "issue_create_token", "valid_create_token",
    "create_token_claimed", "record_invalid_create_token",
    "_canonical_payload", "_create_fingerprint",
    "_keyed_create_fingerprint",
    "_create_fingerprint_candidates", "_claim_create_token",
    "_record_create_token", "_token_key",
    "add_pending_contract", "take_pending_contract",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 26
    for name in MOVED_NAMES:
        assert getattr(secret_tokens, name) is getattr(
            create_tokens, name), name
        assert getattr(store, name) is getattr(
            create_tokens, name), name


def test_leaf_imports_without_secret_tokens_or_store():
    code = (
        "import create_tokens, sys; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_create_token_round_trip():
    token = create_tokens.issue_create_token(
        "s3cret", 7, epoch="1")
    assert create_tokens.valid_create_token(
        "s3cret", 7, token, epoch="1")
    assert not create_tokens.valid_create_token(
        "other", 7, token, epoch="1")
    assert not create_tokens.valid_create_token(
        "s3cret", 8, token, epoch="1")
    assert create_tokens.valid_key_id_format("k2027")
    assert not create_tokens.valid_key_id_format("bad id")


def test_pending_contract_round_trip(tmp_path):
    db_path = str(tmp_path / "fz.db")
    store.init_db(db_path)
    create_tokens.add_pending_contract(
        db_path, "tok", {"columns": []},
        "2999-01-01T00:00:00+00:00",
        "2026-12-17T00:00:00+00:00", 10)
    assert create_tokens.take_pending_contract(
        db_path, "tok",
        "2026-12-17T00:00:00+00:00") == {"columns": []}
    assert create_tokens.take_pending_contract(
        db_path, "tok",
        "2026-12-17T00:00:00+00:00") is None
