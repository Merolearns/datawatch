"""Track JS pins: webhook delivery core leaf."""

import subprocess
import sys

import monitor
import webhook_delivery
import webhook_delivery_core

NAMES = [
    "_deliver_webhook", "_record_delivery", "_signing_secret_for",
]


def test_identity_across_leaf_delivery_and_monitor():
    for name in NAMES:
        assert getattr(webhook_delivery, name) is getattr(
            webhook_delivery_core, name)
        assert getattr(monitor, name) is getattr(
            webhook_delivery_core, name)


def test_leaf_imports_without_delivery_or_monitor():
    code = (
        "import sys; import webhook_delivery_core; "
        "assert 'webhook_delivery' not in sys.modules; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_deliver_round_trip(monkeypatch):
    calls = []

    def fake_post(url, payload, timeout, extra_headers, body_bytes):
        calls.append((url, payload, extra_headers))
        return 200

    monkeypatch.setattr(
        webhook_delivery_core.netguard, "post_https_json", fake_post)
    result = webhook_delivery._deliver_webhook(
        "https://example.com/hook", {"a": 1})
    assert result == {"ok": True, "http_status": 200,
                      "error_type": None, "attempts": 1}
    assert calls[0][0] == "https://example.com/hook"
    result = webhook_delivery._deliver_webhook(
        "https://example.com/hook", {"a": 1}, is_probe=True)
    assert result["ok"] is True
    assert calls[1][2] == {"X-DataWatch-Recovery-Test": "1"}


def test_signing_and_record_round_trip(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dw.db")
    secrets, blocked = webhook_delivery._signing_secret_for(
        db_path, 999)
    assert blocked is True or secrets is None
    recorded = []
    monkeypatch.setattr(
        webhook_delivery_core.store, "record_webhook_delivery",
        lambda *a, **k: recorded.append((a, k)))
    webhook_delivery._record_delivery(
        db_path, 1, 2, False,
        {"ok": True, "http_status": 200, "error_type": None,
         "attempts": 1})
    assert recorded[0][1]["http_status"] == 200
    assert recorded[0][0][4] == "delivered"
