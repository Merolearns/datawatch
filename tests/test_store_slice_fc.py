"""Track FC pins: secret rotation and create tokens in a leaf.

The previous-secret rotation machinery and the create-token
claim machinery moved verbatim from store.py into the leaf
module secret_tokens.py. store re-exports every moved name
identically, constants included, so callers are unchanged.
create_dataset_once stays in store.py because it inserts
datasets. secret_tokens is canonical for patching moved names.
"""

from pathlib import Path

import secret_tokens
import store

MOVED_NAMES = [
    "CREATE_TOKEN_MAX_AGE", "INVALID_CREATE_TOKEN_LIMIT",
    "INVALID_CREATE_TOKEN_WINDOW", "DEFAULT_KEY_ID",
    "DEFAULT_PREVIOUS_KEY_ID", "LEGACY_FINGERPRINT_SUNSET",
    "LEGACY_TOKEN_SUNSET", "valid_key_id_format",
    "PREVIOUS_SECRET_WARN_DAYS", "PREVIOUS_SECRET_REFUSE_DAYS",
    "PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS",
    "PREVIOUS_OVERRIDE_ESCALATION_DAYS", "parse_previous_since",
    "previous_secret_age_days",
    "PREVIOUS_SECRET_SIGHTING_GRACE_DAYS",
    "previous_override_effective",
    "previous_secret_verification_allowed",
    "_previous_secret_hash", "record_previous_secret_sighting",
    "previous_secret_first_seen",
    "purge_stale_previous_secret_sightings",
    "claim_previous_secret_alert",
    "mark_previous_secret_alert_sent",
    "PREVIOUS_SECRET_ALERT_SNOOZE_DAYS",
    "snooze_previous_secret_alert",
    "void_previous_secret_alert_snooze",
    "previous_secret_alert_snoozed_until",
    "_snoozed_until_for_hash", "correct_previous_secret_since",
    "corrected_previous_secret_since",
    "recent_overdue_previous_secrets",
    "claim_combined_previous_secret_alert",
    "mark_combined_previous_secret_alert_sent",
    "_previous_cutoff_logged",
    "previous_secret_for_verification", "previous_secret_guard",
    "key_config_error", "_valid_key_id", "_secret_ring",
    "legacy_token_accepted", "legacy_fingerprint_accepted",
    "_create_token_sig", "issue_create_token",
    "valid_create_token", "create_token_claimed",
    "record_invalid_create_token", "_canonical_payload",
    "_create_fingerprint", "_keyed_create_fingerprint",
    "_create_fingerprint_candidates", "_claim_create_token",
    "_record_create_token", "_token_key",
    "add_pending_contract", "take_pending_contract",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 55
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(
            secret_tokens, name), name


def test_secret_tokens_is_a_leaf():
    source = Path(secret_tokens.__file__).read_text(
        encoding="utf-8")
    assert "import store" not in source
    assert secret_tokens.log.name == "store"


def test_create_token_round_trip_through_store():
    token = store.issue_create_token("s3cret", 7, epoch="1")
    assert store.valid_create_token(
        "s3cret", 7, token, epoch="1")
    assert not store.valid_create_token(
        "other", 7, token, epoch="1")
    assert not store.valid_create_token(
        "s3cret", 8, token, epoch="1")


def test_pending_contract_round_trip(tmp_path):
    db = str(tmp_path / "test.db")
    store.init_db(db)
    assert store.add_pending_contract(
        db, "tok", {"columns": []}, 2000.0, 1000.0, 5)
    assert store.take_pending_contract(db, "tok", 1500.0) == {
        "columns": []}
    assert store.take_pending_contract(db, "tok", 1500.0) is None
