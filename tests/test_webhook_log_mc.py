"""Track MC pins: webhook delivery log and counters in webhook_log."""

import pickle
import subprocess
import sys

import export_caps
import store
import webhook_email_tags
import webhook_log

NAMES = (
    "WEBHOOK_LOG_MAX_AGE_DAYS",
    "WEBHOOK_COUNTER_RETENTION_DAYS",
    "WEBHOOK_ATTEMPTED_FAILED",
    "WEBHOOK_PROBE_DELIVERED",
    "WEBHOOK_PROBE_FAILED",
    "WEBHOOK_DROP_REASONS",
    "_counter_cutoff_day",
    "_init_webhook_log",
    "_counter_kinds",
    "record_webhook_delivery",
    "list_webhook_deliveries",
    "webhook_delivery_summary",
    "webhook_dropped_counts",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(webhook_log, name)
        assert getattr(webhook_email_tags, name) is leaf
        assert getattr(store, name) is leaf
    assert webhook_log.WEBHOOK_LOG_MAX_AGE_DAYS == 90
    assert webhook_log.WEBHOOK_COUNTER_RETENTION_DAYS == 90
    assert webhook_log.WEBHOOK_DROP_REASONS == (
        "circuit_open",
        "circuit_probe",
        "dataset_capped",
        "host_capped",
        "global_capped",
        "queue_full",
    )


def test_leaf_imports_without_resident():
    code = (
        "import sys; import webhook_log; "
        "assert 'webhook_email_tags' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_delivery_log_round_trip(tmp_path):
    db = str(tmp_path / "mc.db")
    store.init_db(db)

    webhook_log.record_webhook_delivery(
        db, 1, 10, False, "delivered", http_status=200, attempts=1)
    webhook_log.record_webhook_delivery(
        db, 1, 11, False, "failed", http_status=500, attempts=2)
    webhook_log.record_webhook_delivery(
        db, 1, 12, False, "failed", error_type="circuit_open",
        attempts=0)
    webhook_log.record_webhook_delivery(
        db, 1, 13, False, "failed", http_status=503, attempts=1,
        is_probe=True)
    # Test sends are logged but never counted.
    webhook_log.record_webhook_delivery(
        db, 1, None, True, "failed", http_status=500, attempts=1)

    rows = webhook_log.list_webhook_deliveries(db, 1)
    assert [row["alert_id"] for row in rows] == [None, 13, 12, 11, 10]
    assert rows[-1]["outcome"] == "delivered"
    assert rows[1]["is_probe"] == 1

    summary = webhook_log.webhook_delivery_summary(db, 1)
    assert summary["dropped"] == {"circuit_open": 1}
    # The plain failure and the failed probe both count.
    assert summary["attempted_failed"] == 2
    assert summary["probe_failed"] == 1
    assert summary["probe_delivered"] == 0
    assert summary["counting_since"] is not None
    assert webhook_log.webhook_dropped_counts(db, 1) == {
        "circuit_open": 1}


def test_counter_kinds_and_prune_cap(tmp_path, monkeypatch):
    assert webhook_log._counter_kinds(True, "failed", None, 1) == []
    assert webhook_log._counter_kinds(False, "delivered", None, 1) == []
    assert webhook_log._counter_kinds(
        False, "failed", "queue_full", 0) == ["queue_full"]
    assert webhook_log._counter_kinds(
        False, "failed", None, 1, is_probe=True) == [
            webhook_log.WEBHOOK_PROBE_FAILED,
            webhook_log.WEBHOOK_ATTEMPTED_FAILED]

    db = str(tmp_path / "mc-prune.db")
    store.init_db(db)
    monkeypatch.setattr(
        export_caps, "WEBHOOK_LOG_KEEP_PER_DATASET", 2)
    for alert_id in range(4):
        webhook_log.record_webhook_delivery(
            db, 7, alert_id, False, "delivered", attempts=1)
    rows = webhook_log.list_webhook_deliveries(db, 7, limit=10)
    assert [row["alert_id"] for row in rows] == [3, 2]


def test_pickle_by_leaf_path():
    blob = pickle.dumps(webhook_log.record_webhook_delivery)
    assert pickle.loads(blob) is webhook_log.record_webhook_delivery
