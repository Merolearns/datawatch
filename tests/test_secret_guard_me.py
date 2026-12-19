"""Track ME pins: previous-secret startup guard leaf.

The previous-secret startup guard and the key config check
moved verbatim from secret_tokens.py into secret_guard.py.
secret_tokens and store re-export both names identically,
so callers are unchanged. Patch secret_guard for the moved
names.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import secret_guard
import secret_tokens
import store

MOVED_NAMES = [
    "previous_secret_guard",
    "key_config_error",
]

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def _days_ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%d")


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 2
    for name in MOVED_NAMES:
        assert getattr(secret_tokens, name) is getattr(
            secret_guard, name), name
        assert getattr(store, name) is getattr(
            secret_guard, name), name


def test_leaf_imports_without_secret_tokens_or_store():
    code = (
        "import secret_guard, sys; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_guard_round_trip():
    guard = secret_guard.previous_secret_guard
    # No previous secret: no error, no warning.
    assert guard("", _days_ago(30), now=NOW) == ("", "")
    # Within the window: quiet.
    assert guard("old", _days_ago(7), now=NOW) == ("", "")
    # Past seven days: warning only.
    error, warning = guard("old", _days_ago(8), now=NOW)
    assert error == "" and "8 days" in warning
    # Past fourteen: refusal naming the override.
    error, warning = guard("old", _days_ago(15), now=NOW)
    assert "15 days" in error
    assert "DATAWATCH_SECRET_PREVIOUS_OVERRIDE" in error
    # Override turns refusal into the warning.
    error, warning = guard(
        "old", _days_ago(30), override=True, now=NOW)
    assert error == "" and "30 days" in warning
    # No recorded date: warning asking for it.
    error, warning = guard("old", "", now=NOW)
    assert error == ""
    assert "DATAWATCH_SECRET_PREVIOUS_SINCE" in warning
    # Unparseable and future dates refuse.
    error, _ = guard("old", "last week", now=NOW)
    assert "YYYY-MM-DD" in error
    error, _ = guard("old", _days_ago(-2), now=NOW)
    assert "future" in error
    # A recorded correction is judged instead of the env date.
    error, warning = guard(
        "old", _days_ago(30), now=NOW,
        corrected_since=_days_ago(3))
    assert error == "" and "corrected" in warning


def test_key_config_error_round_trip():
    check = secret_guard.key_config_error
    # Valid current id, no previous secret: no error.
    assert check("current") == ""
    assert check("k2027", "old", "k2026",
                 current_secret="new") == ""
    # Invalid current id refuses.
    assert "DATAWATCH_SECRET_KEY_ID" in check("bad id!")
    # Previous secret equal to the current secret refuses.
    assert "matches" in check(
        "k2027", "same", "k2026", current_secret="same")
    # Invalid previous id refuses.
    assert "DATAWATCH_SECRET_PREVIOUS_KEY_ID" in check(
        "k2027", "old", "bad id!", current_secret="new")
    # Duplicate ids refuse.
    assert "cannot be told apart" in check(
        "k2027", "old", "k2027", current_secret="new")
    # The previous id is not judged without a previous secret.
    assert check("k2027", "", "bad id!") == ""


def test_pickle_by_leaf_path():
    blob = pickle.dumps(secret_guard.previous_secret_guard)
    assert pickle.loads(blob) is \
        secret_guard.previous_secret_guard


def test_pickle_by_pre_move_path():
    # A pickle written before the move names secret_tokens;
    # it must still resolve to the identical leaf function
    # through the re-export.
    blob = pickle.dumps(secret_guard.key_config_error)
    blob = blob.replace(
        b"csecret_guard\n", b"csecret_tokens\n")
    assert pickle.loads(blob) is secret_guard.key_config_error
