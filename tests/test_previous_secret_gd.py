"""Track GD pins: previous-secret sighting and alerts leaf.

The previous-secret sighting and alert machinery moved
verbatim from secret_tokens.py into previous_secret.py.
secret_tokens and store re-export every moved name
identically, constants included, so callers are unchanged.
previous_secret is canonical for patching moved names.
"""

import subprocess
import sys
from datetime import datetime, timezone

import previous_secret
import secret_tokens
import store

MOVED_NAMES = [
    "PREVIOUS_SECRET_WARN_DAYS",
    "PREVIOUS_SECRET_REFUSE_DAYS",
    "PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS",
    "PREVIOUS_OVERRIDE_ESCALATION_DAYS",
    "PREVIOUS_SECRET_SIGHTING_GRACE_DAYS",
    "PREVIOUS_SECRET_ALERT_SNOOZE_DAYS",
    "parse_previous_since", "previous_secret_age_days",
    "previous_override_effective",
    "previous_secret_verification_allowed",
    "_previous_secret_hash",
    "record_previous_secret_sighting",
    "previous_secret_first_seen",
    "purge_stale_previous_secret_sightings",
    "claim_previous_secret_alert",
    "mark_previous_secret_alert_sent",
    "snooze_previous_secret_alert",
    "void_previous_secret_alert_snooze",
    "previous_secret_alert_snoozed_until",
    "_snoozed_until_for_hash",
    "correct_previous_secret_since",
    "corrected_previous_secret_since",
    "recent_overdue_previous_secrets",
    "claim_combined_previous_secret_alert",
    "mark_combined_previous_secret_alert_sent",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 25
    for name in MOVED_NAMES:
        assert getattr(secret_tokens, name) is getattr(
            previous_secret, name), name
        assert getattr(store, name) is getattr(
            previous_secret, name), name


def test_leaf_imports_without_secret_tokens_or_store():
    code = (
        "import previous_secret, sys; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_sighting_and_alert_round_trip(tmp_path):
    db = str(tmp_path / "gd.db")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    first = previous_secret.record_previous_secret_sighting(
        db, "old-secret", "k2026", now=now)
    assert first == "2026-12-17"
    assert previous_secret.previous_secret_first_seen(
        db, "old-secret") == "2026-12-17"
    assert previous_secret.claim_previous_secret_alert(
        db, "old-secret", "2026-12-17")
    previous_secret.mark_previous_secret_alert_sent(
        db, "old-secret", "2026-12-17")
    assert not previous_secret.claim_previous_secret_alert(
        db, "old-secret", "2026-12-17")
    assert previous_secret.claim_combined_previous_secret_alert(
        db, "2026-12-17")
    previous_secret.mark_combined_previous_secret_alert_sent(
        db, "2026-12-17")
    assert not (
        previous_secret.claim_combined_previous_secret_alert(
            db, "2026-12-17"))


def test_snooze_and_correction_round_trip(tmp_path):
    db = str(tmp_path / "gd.db")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    until = previous_secret.snooze_previous_secret_alert(
        db, "old-secret", "k2026", days=3, now=now)
    assert until == "2026-12-19"
    assert (
        previous_secret.previous_secret_alert_snoozed_until(
            db, "old-secret", now=now) == "2026-12-19")
    ok, error = previous_secret.correct_previous_secret_since(
        db, "old-secret", "k2026",
        corrected_since="2026-12-10",
        reason="recorded date was wrong", now=now)
    assert ok, error
    assert previous_secret.corrected_previous_secret_since(
        db, "old-secret") == "2026-12-10"
    assert previous_secret.parse_previous_since(
        "2026-12-10") is not None
    assert previous_secret.parse_previous_since(
        "not-a-date") is None
