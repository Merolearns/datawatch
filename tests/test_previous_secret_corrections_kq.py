"""Track KQ pins: previous-secret corrections leaf.

The rotation-date correction machinery moved verbatim
from previous_secret.py into
previous_secret_corrections.py. previous_secret,
secret_tokens, and store re-export both names
identically, so callers are unchanged. Patch
previous_secret_corrections for the moved names.
"""

import subprocess
import sys
from datetime import datetime, timezone

import previous_secret
import previous_secret_corrections
import secret_tokens
import store

MOVED_NAMES = [
    "correct_previous_secret_since",
    "corrected_previous_secret_since",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 2
    for name in MOVED_NAMES:
        assert getattr(previous_secret, name) is getattr(
            previous_secret_corrections, name), name
        assert getattr(secret_tokens, name) is getattr(
            previous_secret_corrections, name), name
        assert getattr(store, name) is getattr(
            previous_secret_corrections, name), name


def test_leaf_imports_without_previous_secret_or_store():
    code = (
        "import previous_secret_corrections, sys; "
        "assert 'previous_secret' not in sys.modules; "
        "assert 'secret_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_correction_round_trip(tmp_path):
    db = str(tmp_path / "kq.db")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    assert previous_secret_corrections.\
        corrected_previous_secret_since(db, "old-secret") == ""
    ok, error = previous_secret_corrections.\
        correct_previous_secret_since(
            db, "old-secret", "k2026",
            corrected_since="2026-12-10",
            reason="recorded date was wrong", now=now)
    assert ok, error
    assert previous_secret_corrections.\
        corrected_previous_secret_since(
            db, "old-secret") == "2026-12-10"
    assert previous_secret.corrected_previous_secret_since(
        db, "old-secret") == "2026-12-10"


def test_correction_validation_refusals(tmp_path):
    db = str(tmp_path / "kq.db")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    ok, error = previous_secret_corrections.\
        correct_previous_secret_since(
            db, "", corrected_since="2026-12-10",
            reason="x", now=now)
    assert not ok and "No previous secret" in error
    ok, error = previous_secret_corrections.\
        correct_previous_secret_since(
            db, "old-secret", corrected_since="not-a-date",
            reason="x", now=now)
    assert not ok and "YYYY-MM-DD" in error
    ok, error = previous_secret_corrections.\
        correct_previous_secret_since(
            db, "old-secret", corrected_since="2026-12-10",
            reason="", now=now)
    assert not ok and "reason is required" in error
    ok, error = previous_secret_corrections.\
        correct_previous_secret_since(
            db, "old-secret", corrected_since="2026-12-25",
            reason="x", now=now)
    assert not ok and "future" in error
    assert previous_secret_corrections.\
        corrected_previous_secret_since(db, "old-secret") == ""
