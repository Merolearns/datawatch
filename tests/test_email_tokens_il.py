"""Track IL pins: account email and tokens in a leaf module.

The account email helpers, verification token helpers, and
alert email claims moved verbatim from webhook_email_tags.py
into the leaf module email_tokens.py. webhook_email_tags (and
store through it) re-exports every moved name identically, so
callers are unchanged. email_tokens is canonical for patching
the moved names and constants.
"""

import subprocess
import sys
from pathlib import Path

import email_tokens
import store
import webhook_email_tags

MOVED_NAMES = [
    "EMAIL_TOKEN_TTL_SECONDS", "EMAIL_TOKEN_MAX_PER_HOUR",
    "_init_email", "get_user_by_email", "set_user_email",
    "create_email_token", "peek_email_token",
    "consume_email_token", "invalidate_email_tokens",
    "mark_email_verified", "claim_alert_email",
    "release_alert_email", "get_alert_email_target",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 13
    for name in MOVED_NAMES:
        assert getattr(webhook_email_tags, name) is getattr(
            email_tokens, name), name
        assert getattr(store, name) is getattr(
            email_tokens, name), name
    assert email_tokens.EMAIL_TOKEN_TTL_SECONDS == 30 * 60
    assert email_tokens.EMAIL_TOKEN_MAX_PER_HOUR == 5


def test_leaf_does_not_import_webhook_email_tags_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import email_tokens; "
        "assert 'webhook_email_tags' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_email_token_round_trip(tmp_path):
    db = str(tmp_path / "il.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")

    email_tokens.set_user_email(db, user_id, "owner@example.com")
    assert email_tokens.get_user_by_email(
        db, "owner@example.com")["id"] == user_id
    assert email_tokens.create_email_token(
        db, user_id, "verify", "owner@example.com", "raw-token")
    peeked = email_tokens.peek_email_token(db, "raw-token", "verify")
    assert peeked["user_id"] == user_id
    assert email_tokens.consume_email_token(db, "raw-token", "verify")
    assert email_tokens.peek_email_token(
        db, "raw-token", "verify") is None
    assert email_tokens.mark_email_verified(
        db, user_id, "owner@example.com")
    assert not email_tokens.mark_email_verified(
        db, user_id, "other@example.com")


def test_alert_email_claim_round_trip(tmp_path):
    db = str(tmp_path / "il-claim.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    contract = {
        "name": "orders",
        "columns": [
            {"name": "order_id", "type": "integer",
             "required": True},
        ],
    }
    dataset_id = store.create_dataset(db, user_id, "orders", contract)

    # No verified address and no opt-in: no target.
    assert email_tokens.get_alert_email_target(db, dataset_id) is None
    assert not email_tokens.claim_alert_email(db, None)
    email_tokens.release_alert_email(db, None)
