"""Track RW pins: _previous_sighting_lines moved from
admin_ops_note_previous into admin_ops_note_sighting.

The sighting grace lines (no rotation date recorded for the
previous secret) are built by the leaf; admin_ops_note_previous
re-exports the leaf function and calls it from
_previous_secret_lines, so the rendered operator note is
unchanged. The leaf reads the store helpers through the store
module, so patches on store govern the leaf exactly as they
governed the resident block.
"""

import datetime
import pickle
import subprocess
import sys

from flask import Flask

import admin_ops_note_previous as previous
import admin_ops_note_sighting as leaf
import store


def test_reexport_identity():
    assert previous._previous_sighting_lines is \
        leaf._previous_sighting_lines


def test_module_home():
    assert leaf._previous_sighting_lines.__module__ == \
        "admin_ops_note_sighting"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import admin_ops_note_sighting\n"
        "assert 'admin_ops_note_previous' not in sys.modules\n"
        "assert 'admin_ops_note_sections' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._previous_sighting_lines)
    assert b"admin_ops_note_sighting" in blob
    assert pickle.loads(blob) is leaf._previous_sighting_lines


def test_in_grace_round_trip(tmp_path):
    db_path = str(tmp_path / "sighting.db")
    lines = leaf._previous_sighting_lines(
        db_path, "some-previous-secret", "key-1")
    today = datetime.datetime.now(
        datetime.timezone.utc).date()
    refuse = (today
              + datetime.timedelta(
                  days=store.PREVIOUS_SECRET_REFUSE_DAYS)
              ).isoformat()
    today = today.isoformat()
    assert lines[0] == (
        "Rotation date unknown; previous secret first "
        f"observed: {today} (0 days ago). This is not the "
        "rotation date.")
    assert lines[1] == (
        "Verification stops and startup refuses after: "
        f"{refuse} UTC unless the rotation date is "
        "recorded or the override is set. Forms opened "
        "before rotation then need a reload; remove the "
        "previous secret from the environment to finish.")
    assert lines[2] == (
        "Status: in grace, record "
        "DATAWATCH_SECRET_PREVIOUS_SINCE within "
        f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS} days "
        "of first sighting.")
    assert len(lines) == 3


def test_sighting_is_sticky_round_trip(tmp_path):
    db_path = str(tmp_path / "sighting.db")
    first = leaf._previous_sighting_lines(
        db_path, "some-previous-secret", "key-1")
    second = leaf._previous_sighting_lines(
        db_path, "some-previous-secret", "key-1")
    assert first == second


def test_overdue_round_trip(tmp_path):
    db_path = str(tmp_path / "sighting.db")
    old = datetime.datetime.now(datetime.timezone.utc) \
        - datetime.timedelta(days=30)
    store.record_previous_secret_sighting(
        db_path, "some-previous-secret", "key-1", now=old)
    lines = leaf._previous_sighting_lines(
        db_path, "some-previous-secret", "key-1")
    assert lines[0].endswith(
        "(30 days ago). This is not the rotation date.")
    assert lines[2] == (
        "Status: OVERDUE, no rotation date recorded past "
        f"the {store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
        "-day grace. Record DATAWATCH_SECRET_PREVIOUS_SINCE "
        "or remove the previous secret; it stops verifying "
        "fourteen days after first sighting.")


def test_store_patch_governs_leaf(monkeypatch, tmp_path):
    monkeypatch.setattr(
        store, "previous_secret_age_days", lambda since: 99)
    lines = leaf._previous_sighting_lines(
        str(tmp_path / "sighting.db"),
        "some-previous-secret", "key-1")
    assert "(99 days ago)" in lines[0]
    assert lines[2].startswith("Status: OVERDUE")


def test_resident_round_trip_uses_leaf(monkeypatch):
    monkeypatch.setattr(
        store, "corrected_previous_secret_since",
        lambda path, secret: "")
    monkeypatch.setattr(
        store, "previous_secret_age_days",
        lambda since: None if not since else 3)
    monkeypatch.setattr(
        store, "record_previous_secret_sighting",
        lambda path, secret, key_id: "2026-01-01")
    monkeypatch.setattr(
        store, "parse_previous_since",
        lambda text: datetime.datetime.fromisoformat(text)
        if text else None)
    monkeypatch.setattr(
        store, "previous_override_effective",
        lambda override, until: False)
    monkeypatch.setattr(
        store, "previous_secret_for_verification",
        lambda *args, **kwargs: True)
    monkeypatch.setattr(
        store, "previous_secret_alert_snoozed_until",
        lambda path, secret: "")
    app = Flask(__name__)
    app.config.update(
        DB_PATH="unused.db", SECRET_KEY_PREVIOUS="sekret")
    with app.app_context():
        lines = previous._previous_secret_lines()
    assert (
        "Rotation date unknown; previous secret first "
        "observed: 2026-01-01 (3 days ago). This is not "
        "the rotation date.") in lines
    assert any(
        line.startswith("Status: in grace, record")
        for line in lines)


def test_leaf_patch_does_not_rebind_resident(monkeypatch):
    # The resident holds its own import binding, so patching
    # the leaf attribute alone does not change what
    # admin_ops_note_previous resolves; patch
    # admin_ops_note_sighting for the leaf body itself and
    # admin_ops_note_previous for the resident call site.
    original = leaf._previous_sighting_lines
    monkeypatch.setattr(
        leaf, "_previous_sighting_lines",
        lambda *args: ["sentinel"])
    assert previous._previous_sighting_lines is original
