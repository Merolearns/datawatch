"""Track OJ pins: previous-secret ops note section leaf.

_previous_secret_lines moved verbatim from
admin_ops_note_sections into admin_ops_note_previous.
admin_ops_note_sections re-exports it and admin_ops_note
binds it from there, so the rendered note is unchanged.
admin_ops_note_previous is the canonical patch target.
"""

import datetime
import pickle
import subprocess
import sys

from flask import Flask

import admin_ops_note
import admin_ops_note_previous as leaf
import admin_ops_note_sections as sections
import store


def test_identity_across_chain():
    assert leaf._previous_secret_lines is sections._previous_secret_lines
    assert leaf._previous_secret_lines is admin_ops_note._previous_secret_lines


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import admin_ops_note_previous\n"
        "bad = [m for m in ('admin_ops_note_sections',"
        " 'admin_ops_note') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._previous_secret_lines)
    assert b"admin_ops_note_previous" in blob
    assert pickle.loads(blob) is leaf._previous_secret_lines


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cadmin_ops_note_sections\n_previous_secret_lines\n."
    assert pickle.loads(blob) is leaf._previous_secret_lines


def _app(**config):
    app = Flask(__name__)
    app.config["DB_PATH"] = ":memory:"
    app.config.update(config)
    return app


def test_not_configured_round_trip():
    app = _app()
    with app.app_context():
        lines = leaf._previous_secret_lines()
        assert lines == sections._previous_secret_lines()
    assert lines == [
        "Previous secret: not configured "
        "(no rotation window open)"]


def test_known_since_in_window_round_trip(monkeypatch):
    monkeypatch.setattr(
        store, "corrected_previous_secret_since",
        lambda path, secret: "")
    monkeypatch.setattr(
        store, "previous_secret_age_days", lambda since: 3)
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
    app = _app(
        SECRET_KEY_PREVIOUS="previous-value",
        SECRET_KEY_PREVIOUS_SINCE="2026-12-20")
    with app.app_context():
        lines = leaf._previous_secret_lines()
        assert lines == sections._previous_secret_lines()
    since = datetime.date(2026, 12, 20)
    assert lines[0] == (
        "Previous key id: " + store.DEFAULT_PREVIOUS_KEY_ID)
    assert "Previous secret since: 2026-12-20" in lines
    assert "Previous secret age: 3 days" in lines
    assert ("Remove previous secret by: " + (
        since + datetime.timedelta(
            days=store.PREVIOUS_SECRET_WARN_DAYS)).isoformat()) in lines
    assert ("Startup refuses after: " + (
        since + datetime.timedelta(
            days=store.PREVIOUS_SECRET_REFUSE_DAYS)).isoformat()
        + " without the override") in lines
    assert "Status: in window" in lines
    assert "Previous secret override: off" in lines
    assert "Previous secret verifying now: yes" in lines
    assert "Overdue alert snooze: not snoozed" in lines
    # Counts, ages, and dates only: the configured value
    # itself never appears in the rendered lines.
    assert all("previous-value" not in line for line in lines)
