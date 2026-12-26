"""Track SW pins: the previous-secret override lines moved
from admin_ops_note_previous into admin_ops_note_override.

admin_ops_note_previous re-exports _previous_override_lines;
admin_ops_note_override is the canonical patch target for the
override lines, and admin_ops_note_previous stays the patch
target for the resident call site. Behavior is unchanged:
override status wording, the expired wording, and the
long-running escalation line (track BR), with counts, ages,
and dates only.
"""

import datetime
import os
import pickle
import subprocess
import sys

import pytest
from flask import Flask

import store
import timeutil

import admin_ops_note_override as leaf
import admin_ops_note_previous as previous

SECRET = "sw-pin-previous-secret-value"
KEY_ID = "prevkey1"


def _days_from_today(n):
    return (timeutil.utc_now().date()
            + datetime.timedelta(days=n)).isoformat()


@pytest.fixture()
def db_path(tmp_path):
    path = str(tmp_path / "sw.db")
    store.init_db(path)
    return path


def _app(db_path, **cfg):
    app = Flask(__name__)
    app.config.update(
        DB_PATH=db_path,
        SECRET_KEY_PREVIOUS=SECRET,
        SECRET_KEY_PREVIOUS_ID=KEY_ID,
        SECRET_KEY_PREVIOUS_SINCE="",
        SECRET_KEY_PREVIOUS_OVERRIDE=None,
        SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL="",
        OPS_WEBHOOK_URL="",
    )
    app.config.update(cfg)
    return app


def test_reexport_identity():
    assert previous._previous_override_lines is \
        leaf._previous_override_lines


def test_module_home():
    assert leaf._previous_override_lines.__module__ == \
        "admin_ops_note_override"


def test_store_and_timeutil_bindings_are_the_shared_modules():
    assert leaf.store is store
    assert leaf.timeutil is timeutil


def test_leaf_isolation_subprocess():
    root = os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys\n"
        "import admin_ops_note_override\n"
        "assert 'admin_ops_note_previous' not in sys.modules\n"
        "assert 'admin_ops_note_sections' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        leaf._previous_override_lines, protocol=2)
    assert pickle.loads(blob) is \
        leaf._previous_override_lines
    assert b"admin_ops_note_override" in blob


def test_override_off(db_path):
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 5, None, "")
    assert lines == ["Previous secret override: off"]


def test_override_expired(db_path):
    until = _days_from_today(-2)
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, until)
    assert lines == [
        "Previous secret override: EXPIRED on "
        + until + ", refusal and live cutoff apply"]


def test_override_on_near_expiry_no_escalation(db_path):
    until = _days_from_today(5)
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, until)
    assert lines == [
        "Previous secret override: ON, active "
        "exception, remove with the previous "
        "secret; expires " + until]


def test_override_on_no_expiry_escalates_when_old(db_path):
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, "")
    assert lines[0] == (
        "Previous secret override: ON, active "
        "exception, remove with the previous "
        "secret; no expiry recorded, set "
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL")
    assert len(lines) == 2
    assert lines[1].startswith(
        "Status: OVERRIDE LONG-RUNNING, the "
        "previous secret has been configured "
        "45 days with an override that has "
        "no expiry")


def test_override_on_far_expiry_escalates_when_old(db_path):
    until = _days_from_today(90)
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, until)
    assert len(lines) == 2
    assert "an expiry far out (" + until + ")" in lines[1]


def test_override_on_no_expiry_young_stays_quiet(db_path):
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 10, True, "")
    assert len(lines) == 1
    assert lines[0].startswith(
        "Previous secret override: ON")


def test_escalation_age_at_threshold_stays_quiet(db_path):
    days = store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, days, True, "")
    assert len(lines) == 1


def test_escalation_age_above_threshold_fires(db_path):
    days = store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, days + 1, True, "")
    assert len(lines) == 2
    assert "configured " + str(days + 1) + " days" \
        in lines[1]


def test_far_expiry_at_threshold_stays_quiet(db_path):
    days = store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
    until = _days_from_today(days)
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, until)
    assert len(lines) == 1


def test_far_expiry_above_threshold_fires(db_path):
    days = store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
    until = _days_from_today(days + 1)
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, until)
    assert len(lines) == 2
    assert "an expiry far out (" + until + ")" in lines[1]


def test_store_patch_governs_leaf(db_path, monkeypatch):
    monkeypatch.setattr(
        store, "previous_override_effective",
        lambda override, until: False)
    until = _days_from_today(5)
    lines = leaf._previous_override_lines(
        db_path, SECRET, KEY_ID, 45, True, until)
    assert lines == [
        "Previous secret override: EXPIRED on "
        + until + ", refusal and live cutoff apply"]


def test_resident_round_trip_places_escalation(db_path):
    app = _app(
        db_path,
        SECRET_KEY_PREVIOUS_SINCE=_days_from_today(-45),
        SECRET_KEY_PREVIOUS_OVERRIDE=True)
    with app.app_context():
        lines = previous._previous_secret_lines()
    status = [i for i, line in enumerate(lines)
              if line.startswith(
                  "Previous secret override:")]
    assert len(status) == 1
    assert lines[status[0] + 1].startswith(
        "Status: OVERRIDE LONG-RUNNING")


def test_resident_patch_governs_call_site(db_path, monkeypatch):
    monkeypatch.setattr(
        previous, "_previous_override_lines",
        lambda *args, **kwargs: ["SW SENTINEL LINE"])
    app = _app(
        db_path,
        SECRET_KEY_PREVIOUS_SINCE=_days_from_today(-5))
    with app.app_context():
        lines = previous._previous_secret_lines()
    assert "SW SENTINEL LINE" in lines
    assert not any(
        line.startswith("Previous secret override:")
        for line in lines)


def test_leaf_patch_does_not_rebind_resident(db_path,
                                             monkeypatch):
    monkeypatch.setattr(
        leaf, "_previous_override_lines",
        lambda *args, **kwargs: ["SW SENTINEL LINE"])
    app = _app(
        db_path,
        SECRET_KEY_PREVIOUS_SINCE=_days_from_today(-5))
    with app.app_context():
        lines = previous._previous_secret_lines()
    assert "SW SENTINEL LINE" not in lines
    assert "Previous secret override: off" in lines
