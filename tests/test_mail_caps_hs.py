"""Track HS: mail caps and reserve guard extraction pins."""

import subprocess
import sys

import mail_caps
import mailer

MOVED = [
    "DEFAULT_DAILY_CAP",
    "RECIPIENT_DAILY_CAP",
    "_count",
    "_counters",
    "_counters_lock",
    "_guard_blocked",
    "_persistent_reserve",
    "_pools",
    "_reserve_send",
    "_reset_send_guards",
    "counters",
    "daily_cap",
    "pool_usage",
    "usage",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(mailer, name) is getattr(mail_caps, name), name
    assert mailer.DEFAULT_DAILY_CAP == 100
    assert mailer.RECIPIENT_DAILY_CAP == 20


def test_leaf_imports_without_mailer():
    code = (
        "import sys; import mail_caps; "
        "assert 'mailer' not in sys.modules; "
        "print(mail_caps.daily_cap())"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "100"


def test_cap_and_pool_round_trip(monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "10")
    assert mailer.daily_cap() == 10
    assert mailer._pools("mail") == [("total", 10)]
    assert mailer._pools("alert") == [("total", 10), ("alert", 5)]
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "junk")
    assert mailer.daily_cap() == mailer.DEFAULT_DAILY_CAP
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "0")
    assert mailer.daily_cap() == 0


def test_reserve_and_usage_round_trip(tmp_path, monkeypatch):
    monkeypatch.delenv("DATAWATCH_MAIL_DAILY_CAP", raising=False)
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        assert mailer.usage() == (0, 100)
        blocked, probe_claim = mailer._reserve_send(
            "person@example.com", "alert")
        assert blocked is None
        assert probe_claim is None
        assert mailer.usage() == (1, 100)
        pools = mailer.pool_usage()
        assert pools["alert"] == (1, 50)
        assert pools["other"] == (0, 100)
        assert mailer._guard_blocked("alert") is None
        before = mailer.counters()["sent"]
        assert mailer._count("sent") == before + 1
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)
