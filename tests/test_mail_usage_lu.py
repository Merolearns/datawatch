"""Track LU: mail cap configuration and usage read extraction pins."""

import pickle
import subprocess
import sys

import mail_caps
import mail_usage
import mailer

MOVED = ["DEFAULT_DAILY_CAP", "daily_cap", "pool_usage", "usage"]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(mail_usage, name) is getattr(mail_caps, name), name
        assert getattr(mailer, name) is getattr(mail_usage, name), name
    assert mail_usage.DEFAULT_DAILY_CAP == 100


def test_leaf_imports_without_mail_caps_or_mailer():
    code = (
        "import sys; import mail_usage; "
        "assert 'mail_caps' not in sys.modules; "
        "assert 'mailer' not in sys.modules; "
        "print(mail_usage.daily_cap())"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "100"


def test_daily_cap_round_trip(monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "10")
    assert mail_usage.daily_cap() == 10
    assert mail_caps._pools("mail") == [("total", 10)]
    assert mail_caps._pools("alert") == [("total", 10), ("alert", 5)]
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "junk")
    assert mail_usage.daily_cap() == mail_usage.DEFAULT_DAILY_CAP
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "0")
    assert mail_usage.daily_cap() == 0
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "999999999")
    assert mail_usage.daily_cap() == 100000
    monkeypatch.delenv("DATAWATCH_MAIL_DAILY_CAP")
    assert mail_usage.daily_cap() == 100


def test_usage_round_trip_and_pickle(tmp_path, monkeypatch):
    monkeypatch.delenv("DATAWATCH_MAIL_DAILY_CAP", raising=False)
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        assert mail_usage.usage() == (0, 100)
        blocked, probe_claim = mailer._reserve_send(
            "person@example.com", "alert")
        assert blocked is None
        assert probe_claim is None
        assert mail_usage.usage() == (1, 100)
        assert mail_usage.usage() == mailer.usage()
        pools = mail_usage.pool_usage()
        assert pools["alert"] == (1, 50)
        assert pools["other"] == (0, 100)
        assert pools == mailer.pool_usage()
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)
    assert pickle.loads(pickle.dumps(mail_caps.daily_cap)) is (
        mail_usage.daily_cap)
