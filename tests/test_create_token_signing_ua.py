"""Track UA pins: create-token signing, issuance, and
verification live in create_token_signing; create_tokens
re-exports them and secret_tokens and store keep binding
them from create_tokens, all the identical objects."""

import hashlib
import hmac
import os
import pickle
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import create_token_keys
import create_token_signing
import create_tokens
import secret_tokens
import store

ROOT = Path(__file__).resolve().parent.parent

MOVED = ("_create_token_sig", "issue_create_token",
         "valid_create_token")


def test_identity_chain_at_every_hop():
    for name in MOVED:
        leaf_obj = getattr(create_token_signing, name)
        assert getattr(create_tokens, name) is leaf_obj
        assert getattr(secret_tokens, name) is leaf_obj
        assert getattr(store, name) is leaf_obj


def test_max_age_identity_and_value():
    assert create_token_signing.CREATE_TOKEN_MAX_AGE \
        == 7 * 24 * 3600
    assert create_tokens.CREATE_TOKEN_MAX_AGE \
        == create_token_signing.CREATE_TOKEN_MAX_AGE
    assert secret_tokens.CREATE_TOKEN_MAX_AGE \
        == create_token_signing.CREATE_TOKEN_MAX_AGE
    assert store.CREATE_TOKEN_MAX_AGE \
        == create_token_signing.CREATE_TOKEN_MAX_AGE


def test_module_homes():
    for name in MOVED:
        assert getattr(create_token_signing, name).__module__ \
            == "create_token_signing"


def test_collaborators_bound_from_canonical_keys():
    assert create_token_signing._secret_ring \
        is create_token_keys._secret_ring
    assert create_token_signing._valid_key_id \
        is create_token_keys._valid_key_id
    assert create_token_signing.legacy_token_accepted \
        is create_token_keys.legacy_token_accepted
    assert create_token_signing.DEFAULT_KEY_ID \
        == create_token_keys.DEFAULT_KEY_ID
    # The objects the leaf binds are the same objects
    # create_tokens binds from the same canonical home.
    assert create_token_signing._secret_ring \
        is create_tokens._secret_ring
    assert create_token_signing._valid_key_id \
        is create_tokens._valid_key_id


def test_leaf_import_loads_no_facade_modules():
    code = (
        "import sys\n"
        "import create_token_signing\n"
        "for name in ('create_tokens', 'secret_tokens', "
        "'store'):\n"
        "    assert name not in sys.modules, name\n"
        "print('isolated')\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, cwd=str(ROOT), env=env)
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_signature_domains_recomputed():
    def expect(message, secret="s3cret"):
        return hmac.new(
            secret.encode(), message.encode(),
            hashlib.sha256).hexdigest()[:32]

    sig = create_token_signing._create_token_sig
    assert sig("s3cret", 7, "", 1700000000, "rawtok") \
        == expect("7:1700000000:rawtok")
    assert sig("s3cret", 7, "ep1", 1700000000, "rawtok") \
        == expect("v2:7:ep1:1700000000:rawtok")
    assert sig("s3cret", 7, "ep1", 1700000000, "rawtok",
               key_id="current") \
        == expect("v3:current:7:ep1:1700000000:rawtok")


def test_issue_and_validate_round_trip():
    issue = create_token_signing.issue_create_token
    valid = create_token_signing.valid_create_token
    token = issue("s3cret", 7)
    parts = token.split(".")
    assert len(parts) == 4 and parts[3] == "current"
    assert valid("s3cret", 7, token) == token
    assert valid("other", 7, token) == ""
    assert valid("s3cret", 8, token) == ""
    assert valid("s3cret", 7, token, epoch="epX") == ""
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    assert valid("s3cret", 7, tampered) == ""
    kid_swap = ".".join(parts[:3] + ["previous"])
    assert valid("s3cret", 7, kid_swap) == ""
    assert valid("s3cret", 7, "junk") == ""
    assert valid("s3cret", 7, "") == ""
    assert valid("s3cret", 7, None) == ""


def test_epoch_bound_token_round_trip():
    issue = create_token_signing.issue_create_token
    valid = create_token_signing.valid_create_token
    token = issue("s3cret", 7, epoch="ep1")
    assert valid("s3cret", 7, token, epoch="ep1") == token
    assert valid("s3cret", 7, token) == ""


def test_bad_key_id_falls_back_to_default_label():
    token = create_token_signing.issue_create_token(
        "s3cret", 7, key_id="bad kid!")
    assert token.split(".")[3] == "current"


def test_rotation_window_is_key_id_bound():
    issue = create_token_signing.issue_create_token
    valid = create_token_signing.valid_create_token
    # A token carrying the previous key id verifies against
    # the previous secret during the rotation window.
    prev_tok = issue("oldsecret", 7, key_id="previous")
    assert valid("newsecret", 7, prev_tok,
                 previous_secret="oldsecret") == prev_tok
    assert valid("newsecret", 7, prev_tok) == ""
    # A token carrying the current key id verifies only
    # against the secret currently holding that id, even
    # when the same value is configured as previous.
    cur_tok = issue("oldsecret", 7)
    assert valid("newsecret", 7, cur_tok,
                 previous_secret="oldsecret") == ""


def test_legacy_three_part_token_and_sunset():
    valid = create_token_signing.valid_create_token
    issued = int(time.time())
    raw = "legacyraw"
    sig = create_token_signing._create_token_sig(
        "s3cret", 7, "", issued, raw)
    legacy = "%d.%s.%s" % (issued, raw, sig)
    assert valid("s3cret", 7, legacy) == legacy
    before = datetime(2027, 1, 13, 23, 59,
                      tzinfo=timezone.utc)
    at = datetime(2027, 1, 14, 0, 0, tzinfo=timezone.utc)
    assert valid("s3cret", 7, legacy, now=before) == legacy
    assert valid("s3cret", 7, legacy, now=at) == ""


def test_age_bound():
    valid = create_token_signing.valid_create_token
    sig = create_token_signing._create_token_sig
    max_age = create_token_signing.CREATE_TOKEN_MAX_AGE

    def keyed(issued):
        s = sig("s3cret", 7, "", issued, "rawtok",
                key_id="current")
        return "%d.rawtok.%s.current" % (issued, s)

    now = int(time.time())
    assert valid("s3cret", 7, keyed(now - max_age - 5)) == ""
    assert valid("s3cret", 7, keyed(now - 100)) != ""
    assert valid("s3cret", 7, keyed(now + 3600)) == ""


def test_pickle_by_leaf_path_round_trips():
    for name in MOVED:
        obj = getattr(create_token_signing, name)
        restored = pickle.loads(pickle.dumps(obj, protocol=2))
        assert restored is obj


def test_pickle_by_old_path_resolves_through_reexport():
    code = (
        "import pickle\n"
        "import create_token_signing as leaf\n"
        "import create_tokens\n"
        "leaf.issue_create_token.__module__ = "
        "'create_tokens'\n"
        "blob = pickle.dumps(leaf.issue_create_token, "
        "protocol=2)\n"
        "leaf.issue_create_token.__module__ = "
        "'create_token_signing'\n"
        "restored = pickle.loads(blob)\n"
        "assert restored is create_tokens.issue_create_token\n"
        "assert restored is leaf.issue_create_token\n"
        "print('old-path ok')\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, cwd=str(ROOT), env=env)
    assert result.returncode == 0, result.stderr
    assert "old-path ok" in result.stdout


def test_patch_asymmetry_both_directions(monkeypatch):
    original_issue = create_token_signing.issue_create_token
    original_valid = create_token_signing.valid_create_token
    monkeypatch.setattr(
        create_tokens, "issue_create_token", lambda *a: "fake")
    assert create_tokens.issue_create_token() == "fake"
    assert create_token_signing.issue_create_token \
        is original_issue
    assert store.issue_create_token is original_issue
    monkeypatch.setattr(
        create_token_signing, "valid_create_token",
        lambda *a: "fake")
    assert create_token_signing.valid_create_token() == "fake"
    assert create_tokens.valid_create_token is original_valid
    assert store.valid_create_token is original_valid
