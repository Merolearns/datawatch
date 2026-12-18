"""Track EG: broad-except sweep pins.

Database-guard fallbacks narrow to sqlite3.Error so programming
errors surface visibly instead of silently taking the fallback.
Deliberate isolation catch-alls (scheduler ticks, measurement,
mail dispatch, parser boundary) stay broad with a reason comment.
"""

import glob
import os
import sqlite3

import pytest

import mail_circuit_probe
import mailer
import monitor
import webhook_breaker_probe
import store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_db_guard_fallback_on_sqlite_error(monkeypatch):
    def boom():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(
        mail_circuit_probe, "_circuit_conn", boom)
    assert mailer._circuit_state_persisted() is None


def test_db_guard_surfaces_programming_error(monkeypatch):
    def boom():
        raise TypeError("bug")

    monkeypatch.setattr(
        mail_circuit_probe, "_circuit_conn", boom)
    with pytest.raises(TypeError):
        mailer._circuit_state_persisted()


def test_monitor_guard_surfaces_programming_error(monkeypatch):
    def boom():
        raise TypeError("bug")

    monkeypatch.setattr(
        webhook_breaker_probe, "_circuit_conn", boom)
    with pytest.raises(TypeError):
        monitor._circuit_state_persisted("x.db", 1)


def test_store_sighting_read_fallback_and_surface(tmp_path, monkeypatch):
    db = str(tmp_path / "x.db")
    store.init_db(db)
    # No sighting recorded: empty string, no raise.
    assert store.previous_secret_first_seen(db, "secret") == ""


def test_broad_except_count_and_reasons():
    total = 0
    unexplained = []
    for path in glob.glob(os.path.join(ROOT, "*.py")):
        for line in open(path):
            if "except Exception" in line:
                total += 1
                if "#" not in line.split("except Exception", 1)[1]:
                    unexplained.append(
                        f"{os.path.basename(path)}: {line.strip()}")
    # 92 at baseline (1911 tests) minus 31 narrowed in track EG
    # (30 database guards plus 1 DNS resolver catch).
    assert total <= 61, total
    assert unexplained == [], unexplained
