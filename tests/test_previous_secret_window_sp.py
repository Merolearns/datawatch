"""Track SP pins: the verification-window group (rotation
date parsing, age, override, live allowed check, and the
warn, refuse, and sighting-grace constants) lives in
previous_secret_window; previous_secret_sightings
re-exports every name by binding, so previous_secret,
secret_tokens, and store keep the identical objects.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import previous_secret
import previous_secret_sightings
import previous_secret_window
import secret_tokens
import store

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)

FUNCTIONS = (
    "parse_previous_since",
    "previous_secret_age_days",
    "previous_override_effective",
    "previous_secret_verification_allowed",
)
CONSTANTS = (
    "PREVIOUS_SECRET_WARN_DAYS",
    "PREVIOUS_SECRET_REFUSE_DAYS",
    "PREVIOUS_SECRET_SIGHTING_GRACE_DAYS",
)


def test_resident_reexports_are_leaf_objects():
    for name in FUNCTIONS + CONSTANTS:
        assert getattr(previous_secret_sightings, name) is \
            getattr(previous_secret_window, name)


def test_identity_chain_through_facades():
    for name in FUNCTIONS + CONSTANTS:
        leaf = getattr(previous_secret_window, name)
        assert getattr(previous_secret, name) is leaf
        assert getattr(secret_tokens, name) is leaf
        assert getattr(store, name) is leaf


def test_module_home_is_leaf():
    for name in FUNCTIONS:
        assert getattr(previous_secret_window, name).__module__ == \
            "previous_secret_window"


def test_constant_values():
    assert previous_secret_window.PREVIOUS_SECRET_WARN_DAYS == 7
    assert previous_secret_window.PREVIOUS_SECRET_REFUSE_DAYS == 14
    assert \
        previous_secret_window.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS == 7


def test_leaf_isolation_subprocess():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys\n"
        "import previous_secret_window\n"
        "for name in ('previous_secret_sightings', 'previous_secret',"
        " 'secret_tokens', 'store'):\n"
        "    assert name not in sys.modules, name\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in ("parse_previous_since",
                 "previous_secret_verification_allowed"):
        fn = getattr(previous_secret_window, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_old_path_pickle_resolves_through_reexport():
    fn = previous_secret_window.parse_previous_since
    original = fn.__module__
    try:
        fn.__module__ = "previous_secret_sightings"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is fn


def test_parse_previous_since_round_trip():
    parse = previous_secret_window.parse_previous_since
    assert parse("2026-12-01") == datetime(
        2026, 12, 1, tzinfo=timezone.utc)
    assert parse("  2026-12-01  ") == datetime(
        2026, 12, 1, tzinfo=timezone.utc)
    assert parse("") is None
    assert parse(None) is None
    assert parse("12/01/2026") is None
    assert parse("2026-13-01") is None


def test_age_days_round_trip():
    age = previous_secret_window.previous_secret_age_days
    assert age("2026-12-20", now=NOW) == 4
    assert age("2026-12-24", now=NOW) == 0
    assert age("2026-12-31", now=NOW) == -7
    assert age("not-a-date", now=NOW) is None
    assert age("", now=NOW) is None


def test_override_effective_round_trip():
    effective = previous_secret_window.previous_override_effective
    assert effective(False, now=NOW) is False
    assert effective(True, now=NOW) is True
    assert effective(True, "2026-12-24", now=NOW) is True
    assert effective(True, "2026-12-31", now=NOW) is True
    assert effective(True, "2026-12-23", now=NOW) is False
    assert effective(True, "garbage", now=NOW) is False


def test_verification_allowed_window():
    allowed = previous_secret_window.previous_secret_verification_allowed
    assert allowed("s3cret", "2026-12-20", now=NOW) is True
    assert allowed("s3cret", "2026-12-10", now=NOW) is True
    assert allowed("s3cret", "2026-12-09", now=NOW) is False
    assert allowed(
        "s3cret", "2026-12-09", override=True, now=NOW) is True
    assert allowed(
        "s3cret", "2026-12-09", override=True,
        override_until="2026-12-01", now=NOW) is False


def test_verification_allowed_first_seen_basis():
    allowed = previous_secret_window.previous_secret_verification_allowed
    # No basis date at all: still verifies, clock not started.
    assert allowed("s3cret", now=NOW) is True
    # First sighting alone starts the clock.
    assert allowed(
        "s3cret", first_seen_text="2026-12-20", now=NOW) is True
    assert allowed(
        "s3cret", first_seen_text="2026-12-01", now=NOW) is False
    # Earliest credible date wins: a recent recorded date
    # cannot extend the window past an old first sighting.
    assert allowed(
        "s3cret", "2026-12-23",
        first_seen_text="2026-12-01", now=NOW) is False


def test_verification_allowed_no_secret():
    allowed = previous_secret_window.previous_secret_verification_allowed
    assert allowed("", "2026-12-20", now=NOW) is False
    assert allowed(None, "2026-12-20", now=NOW) is False


def test_leaf_patch_governs_leaf_internals(monkeypatch):
    monkeypatch.setattr(
        previous_secret_window, "previous_secret_age_days",
        lambda text, now=None: 99)
    assert previous_secret_window.previous_secret_verification_allowed(
        "s3cret", "2026-12-23", now=NOW) is False
    # The resident re-export binding is the original object,
    # untouched by the leaf patch.
    assert previous_secret_sightings.previous_secret_age_days is not \
        previous_secret_window.previous_secret_age_days


def test_resident_patch_does_not_rebind_leaf(monkeypatch):
    original = previous_secret_window.parse_previous_since
    monkeypatch.setattr(
        previous_secret_sightings, "parse_previous_since",
        lambda text: None)
    assert previous_secret_window.parse_previous_since is original
    assert store.parse_previous_since is original
