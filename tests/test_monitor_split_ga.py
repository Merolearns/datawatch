"""Track GA: webhook delivery extracted from monitor.

monitor re-exports every moved name identically. The leaf never
imports monitor; monitor wires deliver_resolver so patching
monitor._deliver_webhook still reaches delivery paths.
"""

import subprocess
import sys

import monitor
import store
import webhook_delivery

MOVED = (
    "public_origin", "_slack_text", "webhook_payload",
    "webhook_signature_headers", "_signing_secret_for",
    "_deliver_webhook", "_record_delivery", "_execute_webhook_job",
    "drain_job_queue", "_webhook_worker", "dispatch_webhook",
    "webhook_test_payload", "send_test_webhook",
    "_webhook_workers", "_webhook_lock",
)


def test_moved_names_reexport_identically():
    for name in MOVED:
        assert getattr(monitor, name) is getattr(
            webhook_delivery, name), name
    assert webhook_delivery.logger.name == "monitor"


def test_leaf_imports_without_monitor():
    code = (
        "import sys, webhook_delivery; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_payload_signature_and_origin_round_trip(monkeypatch):
    monkeypatch.setenv(
        "DATAWATCH_PUBLIC_ORIGIN", "https://example.com")
    dataset = {"id": 7, "name": "Sales <daily>"}
    alert = {"id": 3, "message": "Score dropped & fell",
             "rule": "score", "created_at": "2026-12-17T00:00:00Z"}
    payload = monitor.webhook_payload(dataset, alert)
    assert payload["text"].startswith(
        "DataWatch alert for Sales &lt;daily&gt;:")
    assert monitor.public_origin() == "https://example.com"
    headers = monitor.webhook_signature_headers(
        "whsec_test", b"{}", timestamp=1700000000,
        delivery_id="abc123")
    assert headers["X-DataWatch-Delivery-Id"] == "abc123"
    assert headers["X-DataWatch-Signature"].startswith("v1=")
    monkeypatch.setenv(
        "DATAWATCH_PUBLIC_ORIGIN", "http://example.com/path")
    try:
        monitor.public_origin()
        raise AssertionError("bad origin accepted")
    except ValueError:
        pass


def test_patched_deliver_reaches_test_send(tmp_path, monkeypatch):
    path = str(tmp_path / "ga.db")
    store.init_db(path)
    user_id = store.create_user(path, "ga-owner", "password-123")
    dataset_id = store.create_dataset(
        path, user_id, "GA sales",
        {"columns": [{"name": "id", "type": "integer"}]})
    store.upsert_dataset_settings(
        path, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    calls = []

    def fake_deliver(url, payload, **kwargs):
        calls.append((url, payload["event"]))
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(monitor, "_deliver_webhook", fake_deliver)
    # Resolvers are late-binding to monitor's current globals.
    assert webhook_delivery._current_deliver() is fake_deliver
    assert webhook_delivery._current_fetch() is monitor.run_due_checks
    result = monitor.send_test_webhook(
        path, store.get_dataset(path, dataset_id))
    assert result["ok"] is True
    assert calls == [("https://hooks.example.com/x", "webhook.test")]
