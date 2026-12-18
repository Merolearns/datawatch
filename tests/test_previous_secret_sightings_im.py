"""Track IM pins: previous-secret sighting leaf.

The sighting and age machinery moved verbatim from
previous_secret.py into previous_secret_sightings.py.
previous_secret, secret_tokens, and store re-export every
moved name identically, constants included, so callers
are unchanged. Patch previous_secret_sightings for the
moved names.
"""

import subprocess
import sys
from datetime import datetime, timedelta, timezone

import previous_secret
import previous_secret_sightings
import secret_tokens
import store

MOVED_NAMES = [
    "PREVIOUS_SECRET_WARN_DAYS",
    "PREVIOUS_SECRET_REFUSE_DAYS",
    "PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS",
    "PREVIOUS_OVERRIDE_ESCALATION_DAYS",
    "PREVIOUS_SECRET_SIGHTING_GRACE_DAYS",
    "parse_previous_since", "previous_secret_age_days",
    "previous_override_effective",
    "previous_secret_verification_allowed",
    "_previous_secret_hash",
    "record_previous_secret_sighting",
    "previous_secret_first_seen",
    "purge_stale_previous_secret_sightings",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 13
    for name in MOVED_NAMES:
        assert getattr(previous_secret, name) is getattr(
            previous_secret_sightings, name), name
        assert getattr(secret_tokens, name) is getattr(
            previous_secret_sightings, name), name
        assert getattr(store, name) is getattr(
            previous_secret_sightings, name), name
    assert previous_secret_sightings.PREVIOUS_SECRET_WARN_DAYS == 7
    assert (
        previous_secret_sightings.PREVIOUS_SECRET_REFUSE_DAYS
        == 14)


def test_leaf_imports_without_previous_secret_or_store():
    code = (
        "import previous_secret_sightings, sys; "
        "assert 'previous_secret' not in sys.modules; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_sighting_and_purge_round_trip(tmp_path):
    db = str(tmp_path / "im.db")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    first = (
        previous_secret_sightings
        .record_previous_secret_sighting(
            db, "old-secret", "k2026", now=now))
    assert first == "2026-12-17"
    assert (
        previous_secret_sightings
        .previous_secret_first_seen(db, "old-secret")
        == "2026-12-17")
    later = now + timedelta(days=200)
    deleted = (
        previous_secret_sightings
        .purge_stale_previous_secret_sightings(
            db, configured_secrets=("old-secret",),
            now=later))
    assert deleted == 0
    deleted = (
        previous_secret_sightings
        .purge_stale_previous_secret_sightings(
            db, now=later))
    assert deleted == 1
    assert (
        previous_secret_sightings
        .previous_secret_first_seen(db, "old-secret") == "")


def test_age_and_verification_round_trip():
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    leaf = previous_secret_sightings
    assert leaf.parse_previous_since("2026-12-10") is not None
    assert leaf.parse_previous_since("not-a-date") is None
    assert leaf.parse_previous_since("") is None
    assert leaf.previous_secret_age_days(
        "2026-12-10", now=now) == 7
    assert leaf.previous_secret_age_days("", now=now) is None
    assert leaf.previous_secret_verification_allowed(
        "old-secret", since_text="2026-12-10", now=now)
    assert not leaf.previous_secret_verification_allowed(
        "old-secret", since_text="2026-11-01", now=now)
    assert leaf.previous_secret_verification_allowed(
        "old-secret", since_text="2026-11-01",
        override=True, now=now)
    assert not leaf.previous_override_effective(
        True, "2026-12-01", now=now)
    assert leaf._previous_secret_hash("old-secret") != "old-secret"
