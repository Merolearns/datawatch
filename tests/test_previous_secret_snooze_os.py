"""Track OS pins: the previous-secret alert snooze group
lives in previous_secret_snooze and is re-exported through
previous_secret, secret_tokens, and store as the identical
objects. Round trips exercise snooze, read-back, void, the
cumulative cap, and the final-window refusal.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import previous_secret
import previous_secret_snooze
import previous_secret_sightings
import secret_tokens
import store

MOVED = (
    "PREVIOUS_SECRET_ALERT_SNOOZE_DAYS",
    "snooze_previous_secret_alert",
    "void_previous_secret_alert_snooze",
    "previous_secret_alert_snoozed_until",
    "_snoozed_until_for_hash",
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def test_identity_across_chain():
    for name in MOVED:
        leaf = getattr(previous_secret_snooze, name)
        assert getattr(previous_secret, name) is leaf
        assert getattr(secret_tokens, name) is leaf
        assert getattr(store, name) is leaf


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import previous_secret_snooze\n"
        "for banned in ('previous_secret', 'secret_tokens',"
        " 'store'):\n"
        "    assert banned not in sys.modules, banned\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_paths():
    func = previous_secret_snooze.snooze_previous_secret_alert
    assert pickle.loads(pickle.dumps(func)) is func
    old = b"cprevious_secret\nsnooze_previous_secret_alert\n."
    assert pickle.loads(old) is func
    old = (b"cprevious_secret\n"
           b"previous_secret_alert_snoozed_until\n.")
    assert pickle.loads(old) is \
        previous_secret_snooze.previous_secret_alert_snoozed_until


def test_snooze_round_trip(tmp_path):
    db = str(tmp_path / "snooze.db")
    until = previous_secret_snooze.snooze_previous_secret_alert(
        db, "secret-a", days=3, now=NOW)
    assert until == "2026-12-22"
    read = previous_secret.previous_secret_alert_snoozed_until
    assert read(db, "secret-a", now=NOW) == "2026-12-22"
    later = NOW + timedelta(days=10)
    assert read(db, "secret-a", now=later) == ""
    assert read(db, "never-snoozed", now=NOW) == ""
    assert read(db, "", now=NOW) == ""


def test_void_round_trip(tmp_path):
    db = str(tmp_path / "void.db")
    snooze = previous_secret_snooze.snooze_previous_secret_alert
    assert snooze(db, "secret-b", days=1, now=NOW) == "2026-12-20"
    digest = previous_secret_sightings._previous_secret_hash(
        "secret-b")
    previous_secret.void_previous_secret_alert_snooze(db, digest)
    read = previous_secret_snooze.previous_secret_alert_snoozed_until
    assert read(db, "secret-b", now=NOW) == ""


def test_cumulative_cap_and_invalid_days(tmp_path):
    db = str(tmp_path / "cap.db")
    snooze = previous_secret_snooze.snooze_previous_secret_alert
    assert snooze(db, "secret-c", days=2, now=NOW) == ""
    assert snooze(db, "secret-c", days=7, now=NOW) == "2026-12-26"
    assert snooze(db, "secret-c", days=1, now=NOW) == ""
    assert snooze(db, "", days=1, now=NOW) == ""


def test_final_window_refusal_and_override(tmp_path):
    db = str(tmp_path / "final.db")
    snooze = previous_secret_snooze.snooze_previous_secret_alert
    since = (NOW.date() - timedelta(days=13)).isoformat()
    assert snooze(db, "secret-d", days=1, now=NOW,
                  since_text=since) == ""
    assert snooze(db, "secret-d", days=1, now=NOW,
                  since_text=since, override=True,
                  override_until="2027-01-01") == "2026-12-20"
