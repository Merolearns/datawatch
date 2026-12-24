"""Track QH pins: send_test_webhook lives in webhook_test_send.

The function moved verbatim out of webhook_delivery; webhook_delivery
and monitor re-export the identical object, its collaborators are the
canonical objects from their home modules, and the deliver callable
is resolved through the webhook_delivery module object at call time
so the deliver_resolver seam keeps governing the test send.
"""

import inspect
import pickle
import subprocess
import sys

import dataset_settings
import monitor
import store
import webhook_admission
import webhook_breaker_outcome
import webhook_delivery
import webhook_delivery_core
import webhook_payload
import webhook_test_send


def test_reexport_identity():
    assert webhook_delivery.send_test_webhook is (
        webhook_test_send.send_test_webhook)
    assert monitor.send_test_webhook is (
        webhook_test_send.send_test_webhook)


def test_collaborator_identity():
    assert webhook_test_send.store is store
    assert webhook_test_send._webhook_admit is (
        webhook_admission._webhook_admit)
    assert webhook_test_send._note_webhook_outcome is (
        webhook_breaker_outcome._note_webhook_outcome)
    assert webhook_test_send._signing_secret_for is (
        webhook_delivery_core._signing_secret_for)
    assert webhook_test_send._record_delivery is (
        webhook_delivery_core._record_delivery)
    assert webhook_test_send.webhook_test_payload is (
        webhook_payload.webhook_test_payload)


def test_signature():
    assert str(inspect.signature(
        webhook_test_send.send_test_webhook)) == "(db_path, dataset)"


def test_pickle_by_leaf_path():
    loaded = pickle.loads(pickle.dumps(
        webhook_test_send.send_test_webhook))
    assert loaded is webhook_test_send.send_test_webhook


def test_old_path_pickle_resolves_through_reexport():
    # A hand-built pickle naming the pre-split module path resolves
    # through webhook_delivery's re-export to the leaf function.
    payload = b"cwebhook_delivery\nsend_test_webhook\n."
    assert pickle.loads(payload) is webhook_test_send.send_test_webhook


def test_import_orders():
    import pathlib
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    for first in ("webhook_test_send", "webhook_delivery", "monitor"):
        code = (
            f"import {first}\n"
            "import webhook_delivery, webhook_test_send\n"
            "assert webhook_delivery.send_test_webhook is "
            "webhook_test_send.send_test_webhook\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, cwd=root)
        assert result.returncode == 0, result.stderr


def _seed(tmp_path, url=None):
    db = str(tmp_path / "qh.db")
    store.init_db(db)
    user_id = store.create_user(db, "qh-owner", "unused")
    dataset_id = store.create_dataset(
        db, user_id, "qh-dataset",
        {"columns": [{"name": "id", "allowed": ["ok"]}]})
    if url is not None:
        dataset_settings.upsert_dataset_settings(
            db, dataset_id, {"webhook_url": url})
    return db, store.get_dataset(db, dataset_id)


def test_no_url_returns_none(tmp_path):
    db, dataset = _seed(tmp_path)
    assert webhook_test_send.send_test_webhook(db, dataset) is None


def test_round_trip_through_resolver(tmp_path, monkeypatch):
    db, dataset = _seed(tmp_path, url="https://example.test/hook")
    calls = []

    def fake_deliver(url, payload, signing_secret=None):
        calls.append((url, payload, signing_secret))
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(
        webhook_delivery, "deliver_resolver", lambda: fake_deliver)
    result = webhook_test_send.send_test_webhook(db, dataset)
    assert result == {"ok": True, "http_status": 200,
                      "error_type": None, "attempts": 1}
    assert len(calls) == 1
    assert calls[0][0] == "https://example.test/hook"
    assert isinstance(calls[0][1], dict)
    import webhook_log
    rows = webhook_log.list_webhook_deliveries(db, dataset["id"])
    assert len(rows) == 1
    assert rows[0]["is_test"]


def test_current_deliver_patch_on_delivery_module_governs(
        tmp_path, monkeypatch):
    db, dataset = _seed(tmp_path, url="https://example.test/hook2")
    seen = []

    def fake_deliver(url, payload, signing_secret=None):
        seen.append(url)
        return {"ok": False, "http_status": 500,
                "error_type": "http", "attempts": 1}

    monkeypatch.setattr(
        webhook_delivery, "_current_deliver", lambda: fake_deliver)
    result = webhook_delivery.send_test_webhook(db, dataset)
    assert result["http_status"] == 500
    assert seen == ["https://example.test/hook2"]
