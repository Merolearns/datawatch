"""Track SK pins: the webhook queue worker loop lives in
webhook_worker, re-exported identically through webhook_delivery
and monitor, and resolves the current deliver function through the
webhook_delivery module object at call time so the deliver_resolver
seam installed by monitor keeps governing worker delivery.
"""

import pickle
import queue as queue_module
import subprocess
import sys
import threading

import monitor
import webhook_delivery
import webhook_guards
import webhook_worker


class _FakeQueue:
    """Minimal stand-in with the fair queue's call shape."""

    def __init__(self):
        self._q = queue_module.Queue()
        self.done = []

    def put_nowait(self, item):
        self._q.put(item)

    def get(self):
        return self._q.get()

    def task_done(self, item=None):
        self.done.append(item)
        self._q.task_done()


def _start_worker(monkeypatch):
    fake_queue = _FakeQueue()
    monkeypatch.setattr(webhook_worker, "_webhook_queue", fake_queue)
    thread = threading.Thread(
        target=webhook_worker._webhook_worker, daemon=True)
    thread.start()
    return fake_queue


def _wait_for(predicate, timeout=5.0):
    step = threading.Event()
    waited = 0.0
    while waited < timeout:
        if predicate():
            return True
        step.wait(0.02)
        waited += 0.02
    return predicate()


def test_reexport_identity_at_every_hop():
    assert webhook_delivery._webhook_worker is \
        webhook_worker._webhook_worker
    assert monitor._webhook_worker is webhook_worker._webhook_worker


def test_module_home():
    assert webhook_worker._webhook_worker.__module__ == \
        "webhook_worker"


def test_collaborator_identity():
    assert webhook_worker._webhook_queue is \
        webhook_guards._webhook_queue
    assert webhook_worker._webhook_queue is \
        webhook_delivery._webhook_queue
    assert webhook_worker.logger is webhook_delivery.logger
    assert webhook_worker._note_webhook_outcome is \
        webhook_guards._note_webhook_outcome


def test_both_import_orders_in_fresh_interpreters():
    for first in ("webhook_worker", "webhook_delivery"):
        code = (
            "import %s, webhook_delivery, webhook_worker; "
            "assert webhook_delivery._webhook_worker is "
            "webhook_worker._webhook_worker" % first)
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(
        webhook_worker._webhook_worker, protocol=2)
    assert pickle.loads(blob) is webhook_worker._webhook_worker


def test_old_path_pickle_resolves_through_reexport():
    fn = webhook_worker._webhook_worker
    original = fn.__module__
    try:
        fn.__module__ = "webhook_delivery"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is fn


def _capture_sinks(monkeypatch):
    recorded = []
    noted = []
    monkeypatch.setattr(
        webhook_worker, "_record_delivery",
        lambda *a, **k: recorded.append((a, k)))
    monkeypatch.setattr(
        webhook_worker, "_note_webhook_outcome",
        lambda *a, **k: noted.append((a, k)))
    return recorded, noted


def test_legacy_item_round_trip_through_delivery_seam(monkeypatch):
    recorded, noted = _capture_sinks(monkeypatch)
    monkeypatch.setattr(
        webhook_worker, "_signing_secret_for",
        lambda db_path, dataset_id: (("s1", None), False))
    calls = []

    def fake_deliver(url, payload, is_probe=False,
                     signing_secret=None):
        calls.append((url, payload, is_probe, signing_secret))
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    # The leaf resolves the deliver function through the
    # webhook_delivery module object, so patching it there governs.
    monkeypatch.setattr(
        webhook_delivery, "_current_deliver", lambda: fake_deliver)
    fake_queue = _start_worker(monkeypatch)
    item = ("db.sqlite", 7, 11, "https://example.invalid/hook",
            {"event": "alert"}, None)
    fake_queue.put_nowait(item)
    assert _wait_for(lambda: len(recorded) == 1)
    assert calls == [("https://example.invalid/hook",
                      {"event": "alert"}, False, ("s1", None))]
    args, kwargs = noted[0]
    assert args[0] == "db.sqlite" and args[1] == 7
    assert args[2]["ok"] is True
    assert kwargs["probe_claim"] is None
    rargs, rkwargs = recorded[0]
    assert rargs[:4] == ("db.sqlite", 7, 11, False)
    assert rkwargs["is_probe"] is False
    assert fake_queue.done == [item]


def test_probe_item_marks_probe(monkeypatch):
    recorded, noted = _capture_sinks(monkeypatch)
    monkeypatch.setattr(
        webhook_worker, "_signing_secret_for",
        lambda db_path, dataset_id: (None, False))
    seen = {}

    def fake_deliver(url, payload, is_probe=False,
                     signing_secret=None):
        seen["is_probe"] = is_probe
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(
        webhook_delivery, "_current_deliver", lambda: fake_deliver)
    fake_queue = _start_worker(monkeypatch)
    claim = ("db", "2026-12-24")
    fake_queue.put_nowait(
        ("db.sqlite", 3, 5, "https://example.invalid/h",
         {"event": "probe"}, claim))
    assert _wait_for(lambda: len(recorded) == 1)
    assert seen["is_probe"] is True
    assert recorded[0][1]["is_probe"] is True
    assert noted[0][1]["probe_claim"] is claim


def test_blocked_signing_skips_delivery(monkeypatch):
    recorded, noted = _capture_sinks(monkeypatch)
    monkeypatch.setattr(
        webhook_worker, "_signing_secret_for",
        lambda db_path, dataset_id: (None, True))
    calls = []
    monkeypatch.setattr(
        webhook_delivery, "_current_deliver",
        lambda: lambda *a, **k: calls.append((a, k)))
    fake_queue = _start_worker(monkeypatch)
    fake_queue.put_nowait(
        ("db.sqlite", 4, 6, "https://example.invalid/h",
         {"event": "alert"}, None))
    assert _wait_for(lambda: len(recorded) == 1)
    assert calls == []
    assert noted[0][0][2]["error_type"] == "signing_unavailable"


def test_job_item_goes_to_job_executor(monkeypatch):
    recorded, noted = _capture_sinks(monkeypatch)
    import jobqueue
    monkeypatch.setattr(
        jobqueue, "claim_id",
        lambda db_path, job_id: {"id": job_id, "kind": "webhook"})
    executed = []
    monkeypatch.setattr(
        webhook_worker, "_execute_webhook_job",
        lambda db_path, job: executed.append((db_path, job)))
    fake_queue = _start_worker(monkeypatch)
    item = ("db.sqlite", 8, 9, "https://example.invalid/h",
            {"_job_id": 42}, None)
    fake_queue.put_nowait(item)
    assert _wait_for(lambda: len(executed) == 1)
    assert executed[0][1]["id"] == 42
    assert recorded == [] and noted == []
    assert fake_queue.done == [item]


def test_unclaimed_job_item_is_skipped(monkeypatch):
    recorded, noted = _capture_sinks(monkeypatch)
    import jobqueue
    monkeypatch.setattr(
        jobqueue, "claim_id", lambda db_path, job_id: None)
    fake_queue = _start_worker(monkeypatch)
    item = ("db.sqlite", 8, 9, "https://example.invalid/h",
            {"_job_id": 43}, None)
    fake_queue.put_nowait(item)
    assert _wait_for(lambda: fake_queue.done == [item])
    assert recorded == [] and noted == []


def test_leaf_attribute_does_not_rebind_delivery_seam(monkeypatch):
    # A _current_deliver attribute set on the leaf itself is never
    # consulted; the worker resolves through webhook_delivery.
    recorded, noted = _capture_sinks(monkeypatch)
    monkeypatch.setattr(
        webhook_worker, "_signing_secret_for",
        lambda db_path, dataset_id: (None, False))
    monkeypatch.setattr(
        webhook_worker, "_current_deliver",
        lambda: (_ for _ in ()).throw(
            AssertionError("leaf attribute must not govern")),
        raising=False)
    calls = []

    def fake_deliver(url, payload, is_probe=False,
                     signing_secret=None):
        calls.append(url)
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(
        webhook_delivery, "_current_deliver", lambda: fake_deliver)
    fake_queue = _start_worker(monkeypatch)
    fake_queue.put_nowait(
        ("db.sqlite", 2, 3, "https://example.invalid/h",
         {"event": "alert"}, None))
    assert _wait_for(lambda: len(recorded) == 1)
    assert calls == ["https://example.invalid/h"]


def test_worker_failure_is_recorded_and_loop_continues(monkeypatch):
    recorded, noted = _capture_sinks(monkeypatch)
    monkeypatch.setattr(
        webhook_worker, "_signing_secret_for",
        lambda db_path, dataset_id: (None, False))

    def flaky_deliver(url, payload, is_probe=False,
                      signing_secret=None):
        if url.endswith("/bad"):
            raise RuntimeError("boom")
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(
        webhook_delivery, "_current_deliver", lambda: flaky_deliver)
    fake_queue = _start_worker(monkeypatch)
    fake_queue.put_nowait(
        ("db.sqlite", 5, 1, "https://example.invalid/bad",
         {"event": "alert"}, None))
    fake_queue.put_nowait(
        ("db.sqlite", 5, 2, "https://example.invalid/good",
         {"event": "alert"}, None))
    assert _wait_for(lambda: len(recorded) == 2)
    assert recorded[0][0][4]["error_type"] == "RuntimeError"
    assert recorded[1][0][4]["ok"] is True
    assert len(fake_queue.done) == 2
