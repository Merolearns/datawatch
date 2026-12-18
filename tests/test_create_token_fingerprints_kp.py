"""Track KP pins: create-token payload fingerprints moved
verbatim from create_tokens.py into
create_token_fingerprints.py. create_tokens, secret_tokens,
and store re-export every name identically.
"""

import subprocess
import sys

import create_token_fingerprints
import create_tokens
import secret_tokens
import store

NAMES = [
    "_canonical_payload", "_create_fingerprint",
    "_keyed_create_fingerprint",
    "_create_fingerprint_candidates",
]


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(create_token_fingerprints, name)
        assert getattr(create_tokens, name) is leaf
        assert getattr(secret_tokens, name) is leaf
        assert getattr(store, name) is leaf


def test_leaf_imports_without_create_tokens_or_store():
    code = (
        "import sys; import create_token_fingerprints; "
        "assert 'create_tokens' not in sys.modules; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True)


def test_fingerprint_round_trip():
    payload = {"b": 2, "a": [1, "x"]}
    assert create_token_fingerprints._canonical_payload(
        payload) == '{"a":[1,"x"],"b":2}'
    legacy = create_token_fingerprints._create_fingerprint(
        payload)
    assert len(legacy) == 64
    keyed = create_token_fingerprints._keyed_create_fingerprint(
        "s3cret", "builder", 7, payload)
    assert keyed.startswith("v1:")
    keyed_v2 = (
        create_token_fingerprints._keyed_create_fingerprint(
            "s3cret", "builder", 7, payload, key_id="k2"))
    assert keyed_v2.startswith("v2:k2:")
    assert keyed != keyed_v2


def test_candidates_round_trip():
    payload = {"name": "orders"}
    primary, candidates = (
        create_token_fingerprints
        ._create_fingerprint_candidates(
            "s3cret", "", "builder", 7, payload))
    assert candidates[0] == primary
    assert primary in candidates
    assert len(candidates) == len(set(candidates))
    legacy_primary, legacy_candidates = (
        create_token_fingerprints
        ._create_fingerprint_candidates(
            "", "", "builder", 7, payload))
    assert legacy_candidates == [legacy_primary]
    assert legacy_primary == (
        create_token_fingerprints._create_fingerprint(payload))
