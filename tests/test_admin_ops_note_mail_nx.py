"""Track NX pins: the mail section of the operator note lives in
admin_ops_note_mail and is re-exported through
admin_ops_note_sections and admin_ops_note unchanged.
"""

import pickle
import subprocess
import sys

import admin_ops_note as note
import admin_ops_note_mail as leaf
import admin_ops_note_sections as sections
import mailer


def test_mail_lines_identity_across_modules():
    assert leaf._mail_lines is sections._mail_lines
    assert leaf._mail_lines is note._mail_lines
    assert leaf._mail_lines.__module__ == "admin_ops_note_mail"


def test_leaf_imports_without_sections_or_note():
    code = (
        "import sys; import admin_ops_note_mail; "
        "assert 'admin_ops_note_sections' not in sys.modules; "
        "assert 'admin_ops_note' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pickle_by_leaf_path_and_old_path():
    assert pickle.loads(pickle.dumps(leaf._mail_lines)) is leaf._mail_lines
    old = b"cadmin_ops_note_sections\n_mail_lines\n."
    assert pickle.loads(old) is leaf._mail_lines


def _stub_mailer(monkeypatch, circuit):
    monkeypatch.setattr(
        mailer, "counters",
        lambda: {"sent": 7, "failed": 2, "capped": 1,
                 "circuit_open": 4})
    monkeypatch.setattr(
        mailer, "pool_usage",
        lambda: {"alert": (3, 60), "other": (5, 40)})
    monkeypatch.setattr(mailer, "daily_cap", lambda: 100)
    monkeypatch.setattr(mailer, "circuit_state", lambda: circuit)


def test_mail_lines_round_trip_sending_normally(monkeypatch):
    _stub_mailer(monkeypatch, {
        "open": False, "probe": False, "resume": "",
        "failures": 0, "probe_resume": None})
    lines = sections._mail_lines()
    assert lines[0] == (
        "Mail this process: sent 7, failed 2, stopped by "
        "daily cap 1, stopped by circuit breaker 4 "
        "(daily cap 100)")
    assert lines[1] == (
        "Mail cap usage today by pool: alert 3 of 60, "
        "other (verification and reset) 5 of 40 daily cap")
    assert lines[2] == "Mail sending: sending normally"


def test_mail_lines_round_trip_circuit_states(monkeypatch):
    _stub_mailer(monkeypatch, {
        "open": False, "probe": False, "resume": "",
        "failures": 3, "probe_resume": None})
    lines = leaf._mail_lines()
    assert "3 of " + str(mailer.CIRCUIT_FAILURES) in lines[2]
    assert "provider failures in the last hour" in lines[2]
    _stub_mailer(monkeypatch, {
        "open": True, "probe": False,
        "resume": "2026-12-24T10:30:00", "failures": 5,
        "probe_resume": None})
    lines = leaf._mail_lines()
    assert lines[2].startswith(
        "Mail sending: paused until 2026-12-24T10:30:00 UTC")
    _stub_mailer(monkeypatch, {
        "open": True, "probe": True,
        "resume": "2026-12-24T10:30:00", "failures": 5,
        "probe_resume": "2026-12-24T10:45:00"})
    lines = leaf._mail_lines()
    assert "recovery test send running after a pause" in lines[2]
    assert "2026-12-24 10:45 UTC" in lines[2]
