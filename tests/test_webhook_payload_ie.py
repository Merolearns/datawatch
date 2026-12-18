"""Track IE: webhook payload slice identity and round trip."""

import subprocess
import sys

import monitor
import webhook_delivery
import webhook_payload

NAMES = [
    "public_origin", "_slack_text", "webhook_payload",
    "webhook_signature_headers", "webhook_test_payload",
]


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(webhook_payload, name)
        assert leaf is getattr(webhook_delivery, name)
        assert leaf is getattr(monitor, name)


def test_leaf_import_without_delivery_or_monitor():
    code = (
        "import sys; import webhook_payload; "
        "assert 'webhook_delivery' not in sys.modules; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_payload_round_trip(monkeypatch):
    monkeypatch.setenv(
        "DATAWATCH_PUBLIC_ORIGIN", "https://example.com")
    dataset = {"id": 7, "name": "Sales *weekly*"}
    alert = {"id": 3, "rule": "score", "message": "Score <dropped>"}
    run = {"id": 11, "score": 90.0, "errors": 2, "total_rows": 50}
    payload = webhook_payload.webhook_payload(dataset, alert, run)
    assert payload["event"] == "alert.created"
    assert payload["run"]["report_url"] == (
        "https://example.com/runs/11")
    assert "<dropped>" not in payload["text"]
    assert webhook_payload.public_origin() == "https://example.com"


def test_signature_and_test_payload_round_trip():
    headers = webhook_payload.webhook_signature_headers(
        "whsec_test", b"{}", timestamp=1700000000,
        delivery_id="abc123")
    assert headers["X-DataWatch-Timestamp"] == "1700000000"
    assert headers["X-DataWatch-Delivery-Id"] == "abc123"
    assert headers["X-DataWatch-Signature"].startswith("v1=")
    test = webhook_payload.webhook_test_payload(
        {"id": 7, "name": "Sales"})
    assert test["event"] == "webhook.test"
    assert test["alert"] is None
