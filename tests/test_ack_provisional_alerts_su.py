"""Track SU pins: provisional backfill alert phase extracted
from ack_alert_lifecycle into the ack_provisional_alerts leaf.

Identity, module home, leaf isolation, pickle by leaf path
(standard pickle API, protocol 2), behavioral round trips
with faked store readers, and the resident seam: the resident
evaluator resolves the leaf function through its own imported
binding.
"""

import datetime
import pickle
import subprocess
import sys

import ack_alert_lifecycle
import ack_provisional_alerts
import store
from ack_provisional_alerts import dispatch_provisional_backfill_alerts

NOW = datetime.datetime(2026, 12, 20, 12, 0, 0)


def _ack(**overrides):
    ack = {
        "id": 7,
        "dataset_id": 3,
        "dataset_name": "Weekly orders",
        "column_name": "amount",
        "rule": "range",
        "ceiling": 4,
        "deviation_bound": None,
        "backfill_provisional_until": "2026-12-23T00:00:00",
    }
    ack.update(overrides)
    return ack


class _Recorder:
    def __init__(self):
        self.webhooks = []
        self.emails = []
        self.alert_rows = []
        self._next_id = 100

    def create_alert(self, db_path, dataset_id, run_id, rule,
                     message, dedupe_key=None):
        self._next_id += 1
        self.alert_rows.append({
            "dataset_id": dataset_id, "run_id": run_id,
            "rule": rule, "message": message,
            "dedupe_key": dedupe_key,
        })
        return self._next_id

    def webhook(self, db_path, dataset, alert):
        self.webhooks.append((dataset, alert))

    def email(self, db_path, dataset, alert):
        self.emails.append((dataset, alert))


def _install(monkeypatch, recorder, confirmed=(), expiring=()):
    monkeypatch.setattr(
        store, "create_alert", recorder.create_alert)
    monkeypatch.setattr(
        store, "confirm_expired_provisional_backfills",
        lambda db_path, now=None: list(confirmed))
    monkeypatch.setattr(
        store, "provisional_backfills_expiring",
        lambda db_path, now=None: list(expiring))


def test_reexport_identity():
    assert (
        ack_alert_lifecycle.dispatch_provisional_backfill_alerts
        is dispatch_provisional_backfill_alerts
    )


def test_module_home():
    assert (
        dispatch_provisional_backfill_alerts.__module__
        == "ack_provisional_alerts"
    )


def test_leaf_binds_store_and_monitor_logger():
    assert ack_provisional_alerts.store is store
    assert ack_provisional_alerts.logger.name == "monitor"


def test_leaf_dispatch_helper_identity():
    import ack_alert_dispatch
    assert (
        ack_provisional_alerts._dispatch_ack_lifecycle_alert
        is ack_alert_dispatch._dispatch_ack_lifecycle_alert
    )


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_provisional_alerts\n"
        "bad = [m for m in ('ack_alert_lifecycle', 'alerts',"
        " 'monitor') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=".",
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol2():
    blob = pickle.dumps(
        dispatch_provisional_backfill_alerts, protocol=2)
    assert b"ack_provisional_alerts" in blob
    assert pickle.loads(blob) is (
        dispatch_provisional_backfill_alerts)


def test_auto_confirmed_round_trip(monkeypatch):
    recorder = _Recorder()
    _install(monkeypatch, recorder, confirmed=[_ack()])
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert len(created) == 1
    alert = created[0]
    assert alert["rule"] == "ack_backfill_auto_confirmed"
    assert alert["dataset_id"] == 3
    assert alert["run_id"] is None
    assert "amount range" in alert["message"]
    assert "up to 4 warnings per delivery" in alert["message"]
    assert "deviation bound" not in alert["message"]
    row = recorder.alert_rows[0]
    assert row["dedupe_key"] == "ack-auto-confirmed:7"
    assert recorder.webhooks[0][0] == {
        "id": 3, "name": "Weekly orders"}
    assert recorder.webhooks[0][1] is alert
    assert recorder.emails[0][1] is alert


def test_auto_confirmed_with_deviation_bound(monkeypatch):
    recorder = _Recorder()
    _install(
        monkeypatch, recorder,
        confirmed=[_ack(deviation_bound="2.5")])
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert "deviation bound of 2.5" in created[0]["message"]


def test_reminder_round_trip(monkeypatch):
    recorder = _Recorder()
    _install(monkeypatch, recorder, expiring=[_ack()])
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert len(created) == 1
    alert = created[0]
    assert alert["rule"] == "ack_backfill_provisional_reminder"
    assert "auto-confirm on 2026-12-23" in alert["message"]
    assert recorder.alert_rows[0]["dedupe_key"] == (
        "ack-provisional-reminder:7:2026-12-23T00:00:00")


def test_whole_file_group_wording(monkeypatch):
    recorder = _Recorder()
    _install(
        monkeypatch, recorder,
        confirmed=[_ack(column_name=None)])
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert "whole file range" in created[0]["message"]


def test_ordering_confirmed_before_reminders(monkeypatch):
    recorder = _Recorder()
    _install(
        monkeypatch, recorder,
        confirmed=[_ack(id=1)], expiring=[_ack(id=2)])
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert [a["rule"] for a in created] == [
        "ack_backfill_auto_confirmed",
        "ack_backfill_provisional_reminder",
    ]


def test_confirm_failure_isolated(monkeypatch):
    recorder = _Recorder()
    _install(monkeypatch, recorder, expiring=[_ack()])

    def boom(db_path, now=None):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(
        store, "confirm_expired_provisional_backfills", boom)
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert [a["rule"] for a in created] == [
        "ack_backfill_provisional_reminder"]


def test_none_alert_skipped(monkeypatch):
    recorder = _Recorder()
    _install(monkeypatch, recorder, confirmed=[_ack()])
    monkeypatch.setattr(
        store, "create_alert", lambda *a, **k: None)
    created = dispatch_provisional_backfill_alerts(
        "unused.db", NOW, recorder.webhook, recorder.email)
    assert created == []
    assert recorder.webhooks == []
    assert recorder.emails == []


def test_resident_resolves_leaf_through_own_binding(monkeypatch):
    sentinel = {"id": 999, "rule": "sentinel"}
    calls = []

    def fake_leaf(db_path, now, dispatch_webhook,
                  dispatch_email_alert):
        calls.append((db_path, now))
        return [sentinel]

    monkeypatch.setattr(
        ack_alert_lifecycle,
        "dispatch_provisional_backfill_alerts", fake_leaf)
    monkeypatch.setattr(
        ack_alert_lifecycle,
        "evaluate_ack_review_deadline_alerts",
        lambda *a, **k: [])
    monkeypatch.setattr(
        store, "expire_orphan_refill_slots",
        lambda db_path, now=None: None)
    monkeypatch.setattr(
        store, "acknowledgement_alert_candidates",
        lambda db_path: [])
    created = ack_alert_lifecycle.evaluate_acknowledgement_alerts(
        "unused.db", NOW,
        dispatch_webhook=lambda *a: None,
        dispatch_email_alert=lambda *a: None,
    )
    assert created == [sentinel]
    assert calls == [("unused.db", NOW)]
