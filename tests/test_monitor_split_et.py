"""Track ET: webhook guards extracted from monitor.

monitor re-exports every moved name identically, constants and
mutable guard state included, so existing callers are unchanged.
Patch targets for tests are webhook_guards, where the code lives.
"""

import monitor
import webhook_guards

NAMES = [
    "WEBHOOK_CIRCUIT_DECAY_SECONDS",
    "WEBHOOK_CIRCUIT_FAILURES",
    "WEBHOOK_CIRCUIT_OPEN_SECONDS",
    "WEBHOOK_CIRCUIT_PROBE_SECONDS",
    "WEBHOOK_DATASET_HOURLY_CAP",
    "WEBHOOK_DATASET_INFLIGHT_CAP",
    "WEBHOOK_DATASET_QUEUE_CAP",
    "WEBHOOK_GLOBAL_HOURLY_CAP",
    "WEBHOOK_HOST_HOURLY_CAP",
    "WEBHOOK_QUEUE_MAX",
    "_FairWebhookQueue",
    "_circuit_conn",
    "_circuit_state_persisted",
    "_claim_probe_persisted",
    "_ensure_backfill_meta",
    "_hourly_guard_conn",
    "_hourly_reserve_persisted",
    "_hourly_scopes",
    "_note_webhook_outcome",
    "_release_probe_persisted",
    "_renew_probe_claim",
    "_reset_webhook_guards",
    "_webhook_admit",
    "_webhook_circuit_dbs",
    "_webhook_failures",
    "_webhook_global_hits",
    "_webhook_guard_lock",
    "_webhook_hits",
    "_webhook_host_hits",
    "_webhook_open_until",
    "_webhook_pending_backfill",
    "_webhook_probe_until",
    "_webhook_queue",
    "last_webhook_backfill",
    "reset_webhook_circuit",
    "webhook_backfill_history",
    "webhook_circuit_probe_until",
    "webhook_circuit_resume",
]


def test_all_38_names_reexported_identically():
    assert len(NAMES) == 38
    for name in NAMES:
        assert getattr(monitor, name) is getattr(
            webhook_guards, name), name


def test_constants_unchanged():
    assert monitor.WEBHOOK_QUEUE_MAX == 100
    assert monitor.WEBHOOK_DATASET_QUEUE_CAP == 50
    assert monitor.WEBHOOK_DATASET_HOURLY_CAP == 120
    assert monitor.WEBHOOK_CIRCUIT_FAILURES == 5


def test_admit_and_outcome_round_trip_through_monitor(tmp_path):
    db = str(tmp_path / "et.db")
    monitor._reset_webhook_guards()
    blocked, claim = monitor._webhook_admit(
        db, 1, url="https://example.com/hook")
    assert blocked is None
    monitor._note_webhook_outcome(db, 1, {"ok": True})
    assert monitor.webhook_circuit_resume(db, 1) is None
    assert monitor.last_webhook_backfill(db) is None
    monitor._reset_webhook_guards()


def test_state_visible_across_modules_after_reset():
    monitor._reset_webhook_guards()
    monitor._webhook_hits[("x", 1)] = [1.0]
    assert webhook_guards._webhook_hits[("x", 1)] == [1.0]
    webhook_guards._reset_webhook_guards()
    assert monitor._webhook_hits == {}
    assert monitor._webhook_queue is webhook_guards._webhook_queue


def test_queue_caps_single_source_of_truth(monkeypatch):
    # monitor-resident enqueue reads caps through webhook_guards,
    # so one knob moves both (track ER precedent).
    import inspect

    source = inspect.getsource(monitor.dispatch_webhook)
    assert "_webhook_guards_module.WEBHOOK_QUEUE_MAX" in source
    assert "_webhook_guards_module" in source
    assert "WEBHOOK_DATASET_QUEUE_CAP" in source
