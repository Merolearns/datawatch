"""Track SI pins: the overdue previous-secret alert
message assembly lives in scheduler_secret_alert_message;
the resident evaluator keeps the environment reads, the
sighting and age computation, the snooze split, the
daily claim, and the delivery, with its injected Slack
text and webhook delivery functions unchanged.
"""

import datetime
import pickle
import subprocess
import sys

import scheduler
import scheduler_secret_alert
import scheduler_secret_alert_message
import store

MOMENT = datetime.datetime(
    2026, 12, 20, 12, 0, tzinfo=datetime.timezone.utc)


def _entry(**kw):
    entry = {
        "secret_hash": "hash1", "key_id": "key1",
        "age_days": 10, "current": True}
    entry.update(kw)
    return entry


def _payload(**over):
    args = dict(
        moment=MOMENT, key_id="key1", age=10,
        verifying=True, override=False, override_until="",
        entry=_entry(), candidates=[_entry()],
        snoozed=[], _slack_text=lambda s: s)
    args.update(over)
    return scheduler_secret_alert_message.build_overdue_payload(
        **args)


def test_reexport_identity():
    assert scheduler_secret_alert.build_overdue_payload is \
        scheduler_secret_alert_message.build_overdue_payload
    assert scheduler.evaluate_previous_secret_alert is \
        scheduler_secret_alert.evaluate_previous_secret_alert


def test_module_home():
    leaf = scheduler_secret_alert_message.build_overdue_payload
    assert leaf.__module__ == "scheduler_secret_alert_message"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import scheduler_secret_alert_message; "
        "assert 'scheduler_secret_alert' not in sys.modules; "
        "assert 'scheduler' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    fn = scheduler_secret_alert_message.build_overdue_payload
    restored = pickle.loads(pickle.dumps(fn, protocol=2))
    assert restored is fn


def test_payload_verifying_single_candidate():
    payload = _payload()
    assert payload["event"] == "previous_secret.overdue"
    assert payload["event_id"] == \
        "previous-secret-overdue-2026-12-20-key1"
    assert payload["key_id"] == "key1"
    assert payload["key_ids"] == ["key1"]
    assert payload["age_days"] == 10
    assert payload["verifying"] is True
    assert isinstance(payload["created_at"], str)
    text = payload["text"]
    assert "has been configured for 10 days" in text
    assert "It still verifies form tokens." in text
    # basis 2026-12-10 plus fourteen days.
    assert "after 2026-12-24 UTC" in text
    assert "Remove DATAWATCH_SECRET_PREVIOUS" in text


def test_payload_override_escalation_wording():
    payload = _payload(
        age=40, override=True, override_until="",
        entry=_entry(age_days=40),
        candidates=[_entry(age_days=40)])
    text = payload["text"]
    assert "only because the override holds" in text
    assert "with no expiry recorded." in text
    assert "The override is long-running" in text


def test_payload_not_verifying_wording():
    payload = _payload(verifying=False)
    text = payload["text"]
    assert "It has stopped verifying form tokens" in text
    assert payload["verifying"] is False


def test_payload_multi_candidate_and_snoozed_note():
    other = {
        "secret_hash": "hash2", "key_id": "key2",
        "age_days": 20, "current": False}
    snoozed = [{
        "secret_hash": "hash3", "key_id": "key3",
        "age_days": 9, "current": False,
        "snoozed_until": "2026-12-25 00:00:00"}]
    payload = _payload(
        candidates=[_entry(), other], snoozed=snoozed)
    text = payload["text"]
    assert "previous secrets" in text
    assert "are past the seven-day rotation window" in text
    assert "Also overdue but snoozed" in text
    assert "key3 (9 days, alerts resume after " \
        "2026-12-25 00:00:00 UTC)" in text
    assert "verification ended" in text
    assert payload["key_ids"] == ["key1", "key2"]
    assert payload["event_id"].endswith("-key1-key2")


def test_patch_leaf_does_not_rebind_resident(monkeypatch):
    original = scheduler_secret_alert.build_overdue_payload
    monkeypatch.setattr(
        scheduler_secret_alert_message,
        "build_overdue_payload", lambda *a: None)
    assert scheduler_secret_alert.build_overdue_payload is original


def _fake_store(monkeypatch, sent):
    monkeypatch.setattr(
        store, "corrected_previous_secret_since",
        lambda db, prev: "2026-12-01")
    monkeypatch.setattr(
        store, "record_previous_secret_sighting",
        lambda db, prev, key_id, now=None: "2026-12-01")
    monkeypatch.setattr(
        store, "previous_secret_age_days",
        lambda since, now=None: 10)
    monkeypatch.setattr(
        store, "_previous_secret_hash", lambda prev: "hash1")
    monkeypatch.setattr(
        store, "_snoozed_until_for_hash",
        lambda db, h, now=None: None)
    monkeypatch.setattr(
        store, "recent_overdue_previous_secrets",
        lambda db, now=None: [])
    monkeypatch.setattr(
        store, "claim_combined_previous_secret_alert",
        lambda db, day: True)
    monkeypatch.setattr(
        store, "previous_secret_verification_allowed",
        lambda *a, **k: True)
    monkeypatch.setattr(
        store, "mark_combined_previous_secret_alert_sent",
        lambda db, day: sent.append(day))
    monkeypatch.setattr(
        store, "_utc_now", lambda: "2026-12-20T00:00:00Z")


ENVIRON = {
    "DATAWATCH_SECRET_PREVIOUS": "oldsecret",
    "DATAWATCH_OPS_WEBHOOK_URL": "https://example.invalid/hook",
    "DATAWATCH_SECRET_PREVIOUS_SINCE": "2026-12-01",
    "DATAWATCH_SECRET_PREVIOUS_KEY_ID": "key1",
}


def test_evaluate_round_trip_real_builder(monkeypatch):
    sent = []
    _fake_store(monkeypatch, sent)
    delivered = []

    def deliver(url, payload):
        delivered.append((url, payload))
        return {"ok": True}

    result = scheduler_secret_alert.evaluate_previous_secret_alert(
        "unused.db", now=MOMENT, environ=dict(ENVIRON),
        _slack_text=lambda s: s, _deliver_webhook=deliver)
    assert result == {"ok": True}
    assert sent == ["2026-12-20"]
    url, payload = delivered[0]
    assert url == "https://example.invalid/hook"
    assert payload["event_id"] == \
        "previous-secret-overdue-2026-12-20-key1"
    assert "has been configured for 10 days" in payload["text"]
    assert payload["created_at"] == "2026-12-20T00:00:00Z"


def test_evaluate_resolves_resident_builder_binding(monkeypatch):
    sent = []
    _fake_store(monkeypatch, sent)
    marker = {"text": "sentinel", "event": "sentinel"}
    monkeypatch.setattr(
        scheduler_secret_alert, "build_overdue_payload",
        lambda *a: marker)
    delivered = []

    def deliver(url, payload):
        delivered.append(payload)
        return {"ok": True}

    result = scheduler_secret_alert.evaluate_previous_secret_alert(
        "unused.db", now=MOMENT, environ=dict(ENVIRON),
        _slack_text=lambda s: s, _deliver_webhook=deliver)
    assert result == {"ok": True}
    assert delivered == [marker]
