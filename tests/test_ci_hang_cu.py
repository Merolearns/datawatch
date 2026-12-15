"""Track CU: webhook worker survives delivery errors.

A raising delivery used to kill the worker thread, stranding
every queued alert behind it and hanging queue joins (the CI
tail stall). The worker now records the failure and keeps
draining.
"""

import threading

import pytest

import mailer
import monitor
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.delenv("DATAWATCH_WEBHOOK_SYNC", raising=False)
    monkeypatch.delenv("DATAWATCH_DB", raising=False)
    mailer._reset_send_guards()
    monitor._reset_webhook_guards()
    yield
    mailer._reset_send_guards()
    monitor._reset_webhook_guards()


def test_worker_survives_raising_delivery(tmp_path, monkeypatch):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    db = app.config["DB_PATH"]
    store.init_db(db)
    user = store.create_user(db, "cu-owner", "hash")
    dataset_id = store.create_dataset(
        db, user, "orders", CONTRACT)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    dataset = store.get_dataset(db, dataset_id)

    calls = []
    lock = threading.Lock()

    def deliver(url, payload, **kwargs):
        with lock:
            calls.append(1)
            first = len(calls) == 1
        if first:
            raise RuntimeError("boom")
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(monitor, "_deliver_webhook", deliver)
    alert = {"id": 1, "rule": "r", "message": "m"}
    monitor.dispatch_webhook(db, dataset, alert)
    monitor.dispatch_webhook(db, dataset, alert)

    done = threading.Event()

    def join_queue():
        monitor._webhook_queue.join()
        done.set()

    threading.Thread(target=join_queue, daemon=True).start()
    assert done.wait(10), "queue join hung: worker died"
    with lock:
        assert len(calls) == 2
