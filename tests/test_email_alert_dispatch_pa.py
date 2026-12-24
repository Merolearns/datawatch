"""Track PA pins: email alert dispatch lives in email_alert_dispatch.

monitor re-exports dispatch_email_alert identically; the leaf
resolves the mailer, store, and engine modules directly, so patching
attributes on those modules still reaches dispatch, and the logger
name stays "monitor".
"""

import pickle
import subprocess
import sys
from pathlib import Path

import email_alert_dispatch
import engine
import mailer
import monitor
import store

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET = {"id": 7, "name": "Daily file"}
ALERT = {"id": 3, "message": "3 errors found"}


def test_identity_monitor_reexport():
    assert monitor.dispatch_email_alert is (
        email_alert_dispatch.dispatch_email_alert)


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import email_alert_dispatch\n"
        "assert 'monitor' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_logger_name_and_identity():
    assert email_alert_dispatch.logger.name == "monitor"
    assert email_alert_dispatch.logger is monitor.logger


def test_leaf_uses_shared_module_objects():
    assert email_alert_dispatch.mailer is mailer
    assert email_alert_dispatch.store is store
    assert email_alert_dispatch.engine is engine
    assert monitor.mailer is mailer
    assert monitor.store is store
    assert monitor.engine is engine


def test_pickle_leaf_path():
    blob = pickle.dumps(email_alert_dispatch.dispatch_email_alert)
    assert pickle.loads(blob) is email_alert_dispatch.dispatch_email_alert


def test_pickle_old_monitor_path():
    blob = b"cmonitor\ndispatch_email_alert\n."
    assert pickle.loads(blob) is email_alert_dispatch.dispatch_email_alert


def _arm_delivery(monkeypatch, sent, dispatch_result=True):
    monkeypatch.setattr(mailer, "is_enabled", lambda: True)
    monkeypatch.setattr(
        store, "get_alert_email_target",
        lambda db_path, dataset_id: "owner@example.com")
    monkeypatch.setattr(
        store, "claim_alert_email", lambda db_path, alert_id: True)
    monkeypatch.setattr(
        mailer, "configured_origin", lambda: "https://example.test")

    def fake_dispatch(target, subject, body, kind=None):
        sent.append((target, subject, body, kind))
        return dispatch_result

    monkeypatch.setattr(mailer, "dispatch", fake_dispatch)


def test_disabled_returns_none(monkeypatch):
    monkeypatch.setattr(mailer, "is_enabled", lambda: False)
    assert monitor.dispatch_email_alert("db", DATASET, ALERT) is None


def test_no_target_returns_none(monkeypatch):
    monkeypatch.setattr(mailer, "is_enabled", lambda: True)
    monkeypatch.setattr(
        store, "get_alert_email_target",
        lambda db_path, dataset_id: None)
    assert monitor.dispatch_email_alert("db", DATASET, ALERT) is None


def test_claim_refused_returns_none(monkeypatch):
    monkeypatch.setattr(mailer, "is_enabled", lambda: True)
    monkeypatch.setattr(
        store, "get_alert_email_target",
        lambda db_path, dataset_id: "owner@example.com")
    monkeypatch.setattr(
        store, "claim_alert_email", lambda db_path, alert_id: False)
    assert monitor.dispatch_email_alert("db", DATASET, ALERT) is None


def test_round_trip_composes_and_queues(monkeypatch):
    sent = []
    _arm_delivery(monkeypatch, sent)
    result = monitor.dispatch_email_alert("db", DATASET, ALERT)
    assert result is True
    assert len(sent) == 1
    target, subject, body, kind = sent[0]
    assert target == "owner@example.com"
    assert subject == "DataWatch alert: Daily file"
    assert kind == "alert"
    assert "DataWatch alert for Daily file:" in body
    assert "3 errors found" in body
    assert "Turn them off on the dataset page in DataWatch." in body


def test_round_trip_run_block_and_report_link(monkeypatch):
    sent = []
    _arm_delivery(monkeypatch, sent)
    run = {
        "id": 11, "score": 90.0, "errors": 3, "total_rows": 100,
        "acknowledgement_excess_detail": None,
    }
    result = monitor.dispatch_email_alert("db", DATASET, ALERT, run)
    assert result is True
    body = sent[0][2]
    assert "Score: 90.0" in body
    assert "Errors: 3" in body
    assert "Rows: 100" in body
    assert "Report: https://example.test/runs/11" in body


def test_dispatch_failure_releases_claim(monkeypatch):
    sent = []
    released = []
    _arm_delivery(monkeypatch, sent, dispatch_result=False)
    monkeypatch.setattr(
        store, "release_alert_email",
        lambda db_path, alert_id: released.append(alert_id))
    result = monitor.dispatch_email_alert("db", DATASET, ALERT)
    assert result is False
    assert released == [3]


def test_monitor_module_rebind_does_not_reach_dispatch(monkeypatch):
    # Documented narrowing: the leaf holds its own references to the
    # mailer/store/engine module objects, so rebinding the names on
    # monitor does not reach dispatch. Attribute patching on the
    # modules themselves still does (see the round trip pins).
    monkeypatch.setattr(mailer, "is_enabled", lambda: False)

    class FakeMailer:
        @staticmethod
        def is_enabled():
            return True

    monkeypatch.setattr(monitor, "mailer", FakeMailer)
    assert monitor.dispatch_email_alert("db", DATASET, ALERT) is None


def test_exception_never_raises(monkeypatch):
    monkeypatch.setattr(mailer, "is_enabled", lambda: True)

    def boom(db_path, dataset_id):
        raise RuntimeError("db gone")

    monkeypatch.setattr(store, "get_alert_email_target", boom)
    assert monitor.dispatch_email_alert("db", DATASET, ALERT) is None
