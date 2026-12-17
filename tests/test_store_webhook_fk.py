"""Track FK pins: webhook log, email, timezone, and tags in a leaf.

The webhook delivery log and counters, email address and token
helpers, user timezone helpers, and dataset tags moved verbatim
from store.py into the leaf module webhook_email_tags.py. store
re-exports every moved name identically, so callers are unchanged.
webhook_email_tags is canonical for patching the constants.
"""

import subprocess
import sys
from pathlib import Path

import store
import webhook_email_tags

MOVED_NAMES = [
    "EMAIL_TOKEN_TTL_SECONDS", "EMAIL_TOKEN_MAX_PER_HOUR",
    "_init_email", "WEBHOOK_LOG_MAX_AGE_DAYS",
    "WEBHOOK_COUNTER_RETENTION_DAYS", "WEBHOOK_ATTEMPTED_FAILED",
    "WEBHOOK_PROBE_DELIVERED", "WEBHOOK_PROBE_FAILED",
    "WEBHOOK_DROP_REASONS", "_counter_cutoff_day",
    "_init_webhook_log", "_init_user_timezone",
    "valid_timezone_name", "set_user_timezone",
    "format_timestamp_in_timezone", "_counter_kinds",
    "record_webhook_delivery", "list_webhook_deliveries",
    "webhook_delivery_summary", "webhook_dropped_counts",
    "get_user_by_email", "set_user_email", "create_email_token",
    "peek_email_token", "consume_email_token",
    "invalidate_email_tokens", "mark_email_verified",
    "claim_alert_email", "release_alert_email",
    "get_alert_email_target", "MAX_TAGS_PER_DATASET",
    "MAX_TAG_LENGTH", "_init_tags", "normalize_tag",
    "list_dataset_tags", "add_dataset_tags", "remove_dataset_tag",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 37
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(
            webhook_email_tags, name), name
    assert store.WEBHOOK_LOG_MAX_AGE_DAYS == 90
    assert store.EMAIL_TOKEN_TTL_SECONDS == 30 * 60
    assert store.MAX_TAGS_PER_DATASET == 10
    assert store.MAX_TAG_LENGTH == 32


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import webhook_email_tags; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_webhook_email_tags_round_trip(tmp_path):
    db = str(tmp_path / "fk.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)

    store.record_webhook_delivery(
        db, dataset_id, None, True, "delivered", http_status=200,
        attempts=1)
    deliveries = store.list_webhook_deliveries(db, dataset_id)
    assert len(deliveries) == 1
    assert deliveries[0]["outcome"] == "delivered"
    summary = store.webhook_delivery_summary(db, dataset_id)
    assert summary["attempted_failed"] == 0

    store.set_user_email(db, user_id, "owner@example.com")
    assert store.get_user_by_email(
        db, "owner@example.com")["id"] == user_id
    assert store.create_email_token(
        db, user_id, "verify", "owner@example.com", "raw-token")
    peeked = store.peek_email_token(db, "raw-token", "verify")
    assert peeked["user_id"] == user_id
    assert store.consume_email_token(db, "raw-token", "verify")
    assert store.peek_email_token(db, "raw-token", "verify") is None

    assert store.valid_timezone_name("America/Los_Angeles")
    assert not store.valid_timezone_name("Not/AZone")
    store.set_user_timezone(db, user_id, "America/Los_Angeles")

    added, error = store.add_dataset_tags(
        db, dataset_id, user_id, ["Client A"])
    assert error is None
    assert added == ["client-a"]
    assert store.list_dataset_tags(db, dataset_id) == ["client-a"]
    assert store.remove_dataset_tag(
        db, dataset_id, user_id, "client-a")
    assert store.list_dataset_tags(db, dataset_id) == []
