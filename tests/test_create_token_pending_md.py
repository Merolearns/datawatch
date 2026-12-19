"""Track MD pins: pending contracts in their own leaf.

The token hash helper and the pending-contract hold and
one-time claim moved verbatim from create_tokens.py into
create_token_pending.py. create_tokens, secret_tokens,
and store re-export every moved name identically, so
callers are unchanged. create_token_pending is canonical
for patching moved names.
"""

import subprocess
import sys

import create_token_pending
import create_tokens
import secret_tokens
import store

MOVED_NAMES = [
    "_token_key", "add_pending_contract",
    "take_pending_contract",
]

NOW = "2026-12-19T00:00:00+00:00"
LATER = "2999-01-01T00:00:00+00:00"


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 3
    for name in MOVED_NAMES:
        assert getattr(create_tokens, name) is getattr(
            create_token_pending, name), name
        assert getattr(secret_tokens, name) is getattr(
            create_token_pending, name), name
        assert getattr(store, name) is getattr(
            create_token_pending, name), name


def test_leaf_imports_without_create_tokens_or_store():
    code = (
        "import create_token_pending, sys; "
        "assert 'create_tokens' not in sys.modules; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_pending_contract_round_trip(tmp_path):
    db_path = str(tmp_path / "md.db")
    store.init_db(db_path)
    assert create_token_pending.add_pending_contract(
        db_path, "tok", {"columns": []}, LATER, NOW, 10)
    # Only the hash is stored: the stored key cannot claim
    # the contract, the raw token can, exactly once.
    stored = create_token_pending._token_key("tok")
    assert stored != "tok"
    assert create_token_pending.take_pending_contract(
        db_path, stored, NOW) is None
    assert create_token_pending.take_pending_contract(
        db_path, "tok", NOW) == {"columns": []}
    assert create_token_pending.take_pending_contract(
        db_path, "tok", NOW) is None
    # Expired records never come back, and the live cap
    # refuses new holds until one is claimed or expires.
    assert create_token_pending.add_pending_contract(
        db_path, "old", {"columns": []}, NOW, NOW, 10)
    assert create_token_pending.take_pending_contract(
        db_path, "old", NOW) is None
    assert create_token_pending.add_pending_contract(
        db_path, "one", {"columns": []}, LATER, NOW, 1)
    assert not create_token_pending.add_pending_contract(
        db_path, "two", {"columns": []}, LATER, NOW, 1)
