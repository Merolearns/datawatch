"""Track KV pins: review-deadline alerts leaf."""

import datetime
import subprocess
import sys
from pathlib import Path

import ack_alert_lifecycle
import ack_review_deadline_alerts
import alerts
import store

NOW = datetime.datetime(2026, 12, 18, tzinfo=datetime.timezone.utc)


def test_identity_across_modules():
    name = "evaluate_ack_review_deadline_alerts"
    assert getattr(ack_alert_lifecycle, name) is getattr(
        ack_review_deadline_alerts, name)
    assert ack_review_deadline_alerts.store is store
    assert ack_review_deadline_alerts.logger.name == "monitor"
    assert alerts.evaluate_acknowledgement_alerts is (
        ack_alert_lifecycle.evaluate_acknowledgement_alerts)


def test_leaf_imports_without_lifecycle_alerts_or_monitor():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_review_deadline_alerts; "
        "assert 'ack_alert_lifecycle' not in sys.modules; "
        "assert 'alerts' not in sys.modules; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def _legacy_ack(**overrides):
    ack = {
        "id": 7,
        "dataset_id": 3,
        "column_name": "channel",
        "rule": "allowed",
        "ceiling": None,
        "observed_count": None,
        "deviation_bound": None,
        "contract_version_id": 1,
        "current_contract_version_id": 1,
        "expires_at": None,
        "schedule_enabled": 1,
        "source_url": None,
        "review_deadline_at": None,
        "review_warned_at": None,
        "review_paused_alerted_at": None,
    }
    ack.update(overrides)
    return ack


def test_deadline_set_round_trip(monkeypatch):
    ack = _legacy_ack()
    monkeypatch.setattr(
        store, "acknowledgement_alert_candidates",
        lambda db_path: [ack])
    monkeypatch.setattr(
        store, "ack_cadence_windows",
        lambda db_path, dataset_id: {"review_days": 30})
    monkeypatch.setattr(
        store, "cadence_basis_snapshot",
        lambda windows, kind, now=None: "basis")
    set_calls = []
    monkeypatch.setattr(
        store, "set_ack_review_deadline",
        lambda db_path, ack_id, deadline, basis=None:
        set_calls.append((ack_id, deadline, basis)) or True)
    dispatched = []

    def fake_dispatch(db_path, ack, rule, message, dedupe,
                      dispatch_webhook, dispatch_email_alert):
        dispatched.append((rule, message, dedupe))
        return {"id": 1, "rule": rule}

    monkeypatch.setattr(
        ack_review_deadline_alerts,
        "_dispatch_ack_lifecycle_alert", fake_dispatch)
    created = ack_review_deadline_alerts \
        .evaluate_ack_review_deadline_alerts(
            "unused.db", NOW, lambda *a: None, lambda *a: None)
    assert [a["rule"] for a in created] == ["ack_review_deadline_set"]
    assert set_calls == [(7, "2027-01-17T00:00:00+00:00", "basis")]
    assert dispatched[0][2] == "ack-review-deadline:7:2027-01-17"
    assert "Review it by 2027-01-17" in dispatched[0][1]


def test_noop_and_not_scheduled_only_round_trip(monkeypatch):
    monkeypatch.setattr(
        store, "acknowledgement_alert_candidates",
        lambda db_path: [])
    created = ack_review_deadline_alerts \
        .evaluate_ack_review_deadline_alerts(
            "unused.db", NOW, lambda *a: None, lambda *a: None)
    assert created == []
    # Legacy but with a real delivery path and no deadline: no
    # deadline is set and nothing alerts.
    ack = _legacy_ack(schedule_enabled=0)
    monkeypatch.setattr(
        store, "acknowledgement_alert_candidates",
        lambda db_path: [ack])
    created = ack_review_deadline_alerts \
        .evaluate_ack_review_deadline_alerts(
            "unused.db", NOW, lambda *a: None, lambda *a: None)
    assert created == []
