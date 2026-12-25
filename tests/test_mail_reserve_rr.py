"""Track RR pins: the persistent mail reserve leaf.

_persistent_reserve moved from mail_caps to mail_reserve.
mail_caps re-exports it and mailer re-exports it onward.
RECIPIENT_DAILY_CAP stays in mail_caps, and the leaf body
reads it through the mail_caps module object at call time,
so patching it on mail_caps governs the reserve exactly
as before.
"""

import datetime
import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import mail_caps
import mail_guard_state
import mail_reserve
import mailer

ROOT = Path(__file__).resolve().parent.parent
TODAY = datetime.date(2026, 12, 24)


@pytest.fixture(autouse=True)
def _no_env_db(monkeypatch):
    monkeypatch.delenv("DATAWATCH_DB", raising=False)
    mail_guard_state.set_db_path(None)
    yield
    mail_guard_state.set_db_path(None)


def test_identity_through_mail_caps():
    assert mail_caps._persistent_reserve is mail_reserve._persistent_reserve


def test_identity_through_mailer():
    assert mailer._persistent_reserve is mail_reserve._persistent_reserve


def test_module_home():
    assert mail_reserve._persistent_reserve.__module__ == "mail_reserve"


def test_logger_is_the_shared_mailer_logger():
    assert mail_reserve.logger is mail_caps.logger
    assert mail_reserve.logger.name == "mailer"


def test_import_order_leaf_first():
    code = (
        "import mail_reserve, mail_caps\n"
        "assert mail_caps._persistent_reserve is "
        "mail_reserve._persistent_reserve\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_import_order_caps_first():
    code = (
        "import mail_caps, mail_reserve\n"
        "assert mail_caps._persistent_reserve is "
        "mail_reserve._persistent_reserve\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(mail_reserve._persistent_reserve, protocol=2)
    assert pickle.loads(blob) is mail_reserve._persistent_reserve


def test_pickle_by_old_path_resolves_through_reexport():
    blob = b"\x80\x02cmail_caps\n_persistent_reserve\n."
    assert pickle.loads(blob) is mail_reserve._persistent_reserve


def test_no_database_returns_none():
    assert mail_reserve._persistent_reserve(
        [("total", 10)], TODAY, recipient="abc123") is None


def test_reserve_round_trip_and_pool_cap(tmp_path):
    db = str(tmp_path / "guard.db")
    mail_guard_state.set_db_path(db)
    pools = [("total", 2)]
    assert mail_reserve._persistent_reserve(pools, TODAY) is True
    assert mail_reserve._persistent_reserve(pools, TODAY) is True
    assert mail_reserve._persistent_reserve(pools, TODAY) is False


def test_recipient_cap_read_through_mail_caps(monkeypatch, tmp_path):
    db = str(tmp_path / "guard.db")
    mail_guard_state.set_db_path(db)
    monkeypatch.setattr(mail_caps, "RECIPIENT_DAILY_CAP", 1)
    pools = [("total", 10)]
    assert mail_reserve._persistent_reserve(
        pools, TODAY, recipient="abc123") is True
    assert mail_reserve._persistent_reserve(
        pools, TODAY, recipient="abc123") is False
    assert mail_reserve._persistent_reserve(
        pools, TODAY, recipient="def456") is True


def test_reserve_send_resolves_reserve_through_mail_caps(monkeypatch):
    calls = []

    def stub(pools, today, recipient=None):
        calls.append((pools, today, recipient))
        return False

    monkeypatch.setattr(mail_caps, "_persistent_reserve", stub)
    mailer._reset_send_guards()
    try:
        reason, claim = mail_caps._reserve_send("a@example.com", "mail")
    finally:
        mailer._reset_send_guards()
    assert reason == "capped"
    assert claim is None
    assert len(calls) == 1


def test_old_days_pruned_on_reserve(tmp_path):
    import sqlite3

    db = str(tmp_path / "guard.db")
    mail_guard_state.set_db_path(db)
    old = datetime.date(2026, 1, 1)
    new = datetime.date(2026, 1, 20)
    assert mail_reserve._persistent_reserve([("total", 10)], old) is True
    assert mail_reserve._persistent_reserve([("total", 10)], new) is True
    conn = sqlite3.connect(db)
    try:
        days = [row[0] for row in conn.execute(
            "SELECT DISTINCT day FROM mail_send_guard ORDER BY day")]
    finally:
        conn.close()
    assert days == [new.isoformat()]
