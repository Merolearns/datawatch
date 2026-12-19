"""Track LL pins: webhook job execution leaf."""

import subprocess
import sys

import jobqueue
import monitor
import store
import webhook_delivery
import webhook_job_exec

NAMES = ["_execute_webhook_job", "drain_job_queue"]


def test_identity_across_leaf_delivery_and_monitor():
    for name in NAMES:
        assert getattr(webhook_job_exec, name) is getattr(
            webhook_delivery, name)
        assert getattr(monitor, name) is getattr(
            webhook_job_exec, name)
    assert webhook_job_exec.logger.name == "monitor"
    assert webhook_job_exec._note_webhook_outcome is (
        webhook_delivery._note_webhook_outcome)


def test_leaf_imports_without_delivery_or_monitor():
    code = (
        "import sys; import webhook_job_exec; "
        "assert 'webhook_delivery' not in sys.modules; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_resolver_wiring_and_patch_seam(monkeypatch):
    assert webhook_job_exec.current_deliver is (
        webhook_delivery._current_deliver)
    assert webhook_job_exec.current_fetch is (
        webhook_delivery._current_fetch)

    def fake_deliver(url, payload, **kwargs):
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(monitor, "_deliver_webhook", fake_deliver)
    # The leaf resolves through webhook_delivery's resolver,
    # which monitor wired to its own current globals.
    assert webhook_job_exec._current_deliver() is fake_deliver
    assert webhook_job_exec._current_fetch() is (
        monitor.run_due_checks)


def _seed(tmp_path):
    path = str(tmp_path / "ll.db")
    store.init_db(path)
    user_id = store.create_user(path, "ll-owner", "password-123")
    dataset_id = store.create_dataset(
        path, user_id, "LL sales",
        {"columns": [{"name": "id", "type": "integer"}]})
    return path, dataset_id


def test_drain_webhook_job_round_trip(tmp_path, monkeypatch):
    path, dataset_id = _seed(tmp_path)
    jobqueue.enqueue(
        path, "webhook", dataset_id,
        {"url": "https://hooks.example.com/x",
         "payload": {"event": "webhook.alert"},
         "alert_id": None})
    calls = []

    def fake_deliver(url, payload, **kwargs):
        calls.append((url, payload["event"],
                      kwargs.get("signing_secret")))
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(monitor, "_deliver_webhook", fake_deliver)
    executed = monitor.drain_job_queue(path)
    assert executed == 1
    assert calls == [
        ("https://hooks.example.com/x", "webhook.alert", None)]
    stats = jobqueue.stats(path)
    assert stats["done"] == 1 and stats["pending"] == 0
    rows = store.list_webhook_deliveries(path, dataset_id)
    assert len(rows) == 1 and rows[0]["outcome"] == "delivered"


def test_drain_fetch_job_round_trip(tmp_path, monkeypatch):
    path, dataset_id = _seed(tmp_path)
    jobqueue.enqueue(path, "fetch", dataset_id, {})
    calls = []

    def fake_fetch(db_path, only_dataset_id=None):
        calls.append((db_path, only_dataset_id))

    monkeypatch.setattr(monitor, "run_due_checks", fake_fetch)
    executed = monitor.drain_job_queue(path)
    assert executed == 1
    # The leaf invokes the callable its _current_fetch returns,
    # which monitor's resolver binds to its current globals.
    assert calls == [(path, dataset_id)]
    assert jobqueue.stats(path)["done"] == 1


def test_drain_retryable_failure_stays_pending(tmp_path,
                                              monkeypatch):
    path, dataset_id = _seed(tmp_path)
    jobqueue.enqueue(
        path, "webhook", dataset_id,
        {"url": "https://hooks.example.com/x",
         "payload": {"event": "webhook.alert"},
         "alert_id": None})

    def failing_deliver(url, payload, **kwargs):
        return {"ok": False, "http_status": 503,
                "error_type": None, "attempts": 2}

    monkeypatch.setattr(monitor, "_deliver_webhook", failing_deliver)
    executed = monitor.drain_job_queue(path)
    assert executed == 1
    stats = jobqueue.stats(path)
    # 5xx retries through the queue; the delivery log records
    # only the final outcome, so nothing is logged yet.
    assert stats["done"] == 0 and stats["dead"] == 0
    assert store.list_webhook_deliveries(path, dataset_id) == []
