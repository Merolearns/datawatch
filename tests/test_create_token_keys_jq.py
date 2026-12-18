"""Track JQ pins: create-token key ring in its own leaf.

The key id labels, secret ring, and legacy sunset checks
moved verbatim from create_tokens.py into
create_token_keys.py. create_tokens, secret_tokens, and
store re-export every moved name identically, constants
included, so callers are unchanged. create_token_keys is
canonical for patching moved names.
"""

import subprocess
import sys
from datetime import datetime, timezone

import create_token_keys
import create_tokens
import secret_tokens
import store

MOVED_NAMES = [
    "DEFAULT_KEY_ID", "DEFAULT_PREVIOUS_KEY_ID",
    "LEGACY_FINGERPRINT_SUNSET", "LEGACY_TOKEN_SUNSET",
    "valid_key_id_format", "_valid_key_id", "_secret_ring",
    "legacy_token_accepted", "legacy_fingerprint_accepted",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 9
    for name in MOVED_NAMES:
        assert getattr(create_tokens, name) is getattr(
            create_token_keys, name), name
        assert getattr(secret_tokens, name) is getattr(
            create_token_keys, name), name
        assert getattr(store, name) is getattr(
            create_token_keys, name), name


def test_leaf_imports_without_create_tokens_or_store():
    code = (
        "import create_token_keys, sys; "
        "assert 'create_tokens' not in sys.modules; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_key_id_and_ring_round_trip():
    assert create_token_keys.valid_key_id_format("k2027")
    assert not create_token_keys.valid_key_id_format("bad id")
    assert not create_token_keys.valid_key_id_format("")
    assert create_token_keys._secret_ring("s3cret") == [
        ("current", "s3cret")]
    assert create_token_keys._secret_ring(
        "new", "old", key_id="k2",
        previous_key_id="k1") == [("k2", "new"), ("k1", "old")]
    assert create_token_keys._secret_ring("") == []
    assert create_token_keys._secret_ring(
        "new", key_id="bad id") == [("current", "new")]


def test_legacy_sunset_round_trip():
    before = datetime(2027, 1, 13, tzinfo=timezone.utc)
    after = datetime(2027, 1, 14, tzinfo=timezone.utc)
    assert create_token_keys.legacy_token_accepted(before)
    assert not create_token_keys.legacy_token_accepted(after)
    assert create_token_keys.legacy_fingerprint_accepted(before)
    assert not create_token_keys.legacy_fingerprint_accepted(
        after)
    # Resident token flow still verifies through the ring.
    token = create_tokens.issue_create_token("s3cret", 7)
    assert create_tokens.valid_create_token("s3cret", 7, token)
    assert not create_tokens.valid_create_token(
        "other", 7, token)
