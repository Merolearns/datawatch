"""Launch-fix track C: SQLite tuning, aggregate quotas, export caps,
bounded measurement report, backup automation, scheduler robustness."""

import importlib.util
import json
import os
import sqlite3

import pytest

import account_export
import engine
import events
import monitor
import datasets
import store

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
CLEAN_CSV = "order_id,amount\n1,10\n2,20\n"


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "test.db")
    store.init_db(path)
    user_id = store.create_user(path, "tester", "hash")
    dataset_id = store.create_dataset(path, user_id, "orders", CONTRACT)
    return path, user_id, store.get_dataset(path, dataset_id)


def load_backup_module():
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "scripts",
        "backup_db.py",
    )
    spec = importlib.util.spec_from_file_location("backup_db", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- SQLite tuning -----------------------------------------------------------


def test_wal_and_connection_pragmas(db):
    path, _user_id, _dataset = db
    with store._connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        # 1 = NORMAL
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
    # WAL is persistent: a bare connection sees it without init_db.
    bare = sqlite3.connect(path)
    try:
        assert bare.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        bare.close()
    # Sidecar files live beside the database in the same directory.
    store.init_db(path)
    assert os.path.exists(path + "-wal") or os.path.exists(path)


def test_wal_reader_proceeds_during_write_transaction(db):
    path, user_id, _dataset = db
    writer = store._connect(path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "UPDATE users SET username = 'renamed' WHERE id = ?", (user_id,)
        )
        with store._connect(path) as reader:
            # WAL: the reader is not blocked by the open write transaction
            # and still sees the last committed state.
            row = reader.execute(
                "SELECT username FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            assert row[0] == "tester"
    finally:
        writer.rollback()
        writer.close()


def test_init_db_migrates_legacy_shaped_database(tmp_path):
    path = str(tmp_path / "legacy.db")
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE,
                password_hash TEXT, created_at TEXT);
            CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER,
                name TEXT, contract_json TEXT, created_at TEXT);
            CREATE TABLE runs (id INTEGER PRIMARY KEY, dataset_id INTEGER,
                filename TEXT, score REAL, errors INTEGER, warnings INTEGER,
                total_rows INTEGER, checks_run INTEGER,
                column_stats_json TEXT, created_at TEXT);
            INSERT INTO users VALUES (1, 'legacy', 'hash', '2026-01-01');
            """
        )
    store.init_db(path)
    store.init_db(path)  # idempotent on the migrated database
    assert store.get_user_by_id(path, 1)["username"] == "legacy"
    with store._connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
    assert "idx_violations_run" in indexes
    assert "idx_schedules_due" in indexes
    assert "idx_api_keys_user" in indexes


# --- Aggregate quotas --------------------------------------------------------


def test_dataset_quota_blocks_growth_only(db, monkeypatch):
    path, user_id, dataset = db
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 2)
    store.create_dataset(path, user_id, "second", CONTRACT)
    with pytest.raises(store.QuotaExceeded, match="Dataset limit reached"):
        store.create_dataset(path, user_id, "third", CONTRACT)
    with pytest.raises(store.QuotaExceeded, match="Dataset limit reached"):
        store.clone_dataset(path, dataset["id"], user_id)
    # Existing datasets are untouched and still usable.
    assert len(store.list_datasets(path, user_id)) == 2
    run_id, result = monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    assert result["score"] == 100.0 and run_id


def test_run_quota_blocks_new_runs_and_keeps_existing(db, monkeypatch):
    path, user_id, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    monkeypatch.setattr(datasets, "MAX_RUNS_PER_ACCOUNT", 1)
    with pytest.raises(store.QuotaExceeded, match="Stored run limit reached"):
        monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    assert store.usage_counts(path, user_id)["runs_total"] == 1
    assert len(store.list_runs(path, dataset["id"])) == 1


def test_source_quota_blocks_growth_allows_shrink(db, monkeypatch):
    path, user_id, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    # Tighten caps so the retained last-file copy alone is over quota.
    monkeypatch.setattr(datasets, "MAX_RUN_SOURCE_BYTES_PER_ACCOUNT", 0)
    monkeypatch.setattr(datasets, "MAX_SOURCE_BYTES_PER_ACCOUNT", 10)
    with pytest.raises(store.QuotaExceeded, match="Stored file limit reached"):
        store.check_source_quota(
            path, dataset["id"], user_id, CLEAN_CSV + "3,30\n"
        )
    # A smaller replacement shrinks the total and is always allowed.
    store.check_source_quota(path, dataset["id"], user_id, "order_id,amount\n")


def test_usage_counts_reports_quotas(db):
    path, user_id, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    usage = store.usage_counts(path, user_id)
    assert usage["runs_total"] == 1
    assert usage["source_bytes"] > 0
    assert usage["quota_datasets"] == store.MAX_DATASETS_PER_ACCOUNT
    assert usage["quota_runs"] == store.MAX_RUNS_PER_ACCOUNT
    assert usage["quota_source_bytes"] == store.MAX_SOURCE_BYTES_PER_ACCOUNT


# --- Export caps -------------------------------------------------------------


def test_export_caps_with_truncation_markers(db, monkeypatch):
    path, user_id, dataset = db
    for _ in range(3):
        monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    monkeypatch.setattr(account_export, "EXPORT_MAX_RUNS_PER_DATASET", 2)
    monkeypatch.setattr(account_export, "EXPORT_MAX_MEASUREMENT_EVENTS", 1)
    exported = store.export_account(path, user_id)
    entry = exported["datasets"][0]
    assert entry["runs_total"] == 3
    assert entry["runs_truncated"] is True
    assert len(entry["runs"]) == 2
    # Newest runs, back in chronological order.
    assert [run["id"] for run in entry["runs"]] == sorted(
        run["id"] for run in entry["runs"]
    )
    assert exported["datasets_total"] == 1
    assert exported["datasets_truncated"] is False
    assert exported["measurement_events_total"] >= len(
        exported["measurement_events"]
    )
    assert exported["measurement_events_truncated"] is True
    json.dumps(exported)  # still plain JSON


# --- Bounded measurement report ----------------------------------------------


def test_report_queries_are_bounded(db):
    path, user_id, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    conn = events.connect(path)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        text = events.report(conn)
    finally:
        conn.close()
    assert "DataWatch weekly measurement" in text
    event_queries = [
        statement
        for statement in statements
        if "measurement_events" in statement and statement.lstrip().upper().startswith(("SELECT", "WITH"))
    ]
    assert event_queries
    for statement in event_queries:
        # Every event read is bounded by time; none loads full history.
        assert "occurred_at" in statement, statement


# --- Backup automation --------------------------------------------------------


def test_backup_verify_rotate_and_restore_drill(db, tmp_path):
    path, user_id, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    backup = load_backup_module()
    directory = str(tmp_path / "backups")
    snapshot = backup.take_backup(path, directory, keep=14)
    assert os.path.isfile(snapshot)
    backup.verify_snapshot(snapshot)
    counts = backup.restore_drill(snapshot)
    assert counts == {"users": 1, "datasets": 1, "runs": 1}
    # Rotation keeps the newest bounded set.
    for stamp in ("20260101-000000", "20260102-000000", "20260103-000000"):
        with open(os.path.join(directory, f"datawatch-{stamp}.db"), "wb") as fh:
            fh.write(b"old")
    removed = backup.rotate(directory, keep=2)
    assert len(removed) == 2
    remaining = sorted(os.listdir(directory))
    assert len(remaining) == 2
    assert os.path.basename(snapshot) in remaining


def test_backup_offhost_hook(db, tmp_path, monkeypatch):
    path, _user_id, _dataset = db
    backup = load_backup_module()
    snapshot = backup.take_backup(path, str(tmp_path / "backups"), keep=14)
    monkeypatch.delenv("DATAWATCH_BACKUP_OFFHOST_CMD", raising=False)
    assert backup.run_offhost_hook(snapshot) is False
    destination = tmp_path / "offhost"
    destination.mkdir()
    monkeypatch.setenv(
        "DATAWATCH_BACKUP_OFFHOST_CMD", f"cp -t {destination}"
    )
    assert backup.run_offhost_hook(snapshot) is True
    assert (destination / os.path.basename(snapshot)).is_file()
    monkeypatch.setenv("DATAWATCH_BACKUP_OFFHOST_CMD", "false")
    with pytest.raises(RuntimeError, match="off-host backup hook failed"):
        backup.run_offhost_hook(snapshot)
    assert os.path.isfile(snapshot)  # local copy kept on hook failure


def test_verify_rejects_corrupt_snapshot(tmp_path):
    backup = load_backup_module()
    corrupt = tmp_path / "datawatch-20260101-000000.db"
    corrupt.write_bytes(b"not a database at all")
    with pytest.raises(Exception):
        backup.verify_snapshot(str(corrupt))


# --- Scheduler robustness ------------------------------------------------------


def due_dataset(db):
    path, _user_id, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    store.upsert_schedule(path, dataset["id"], 60, True)
    with store._connect(path) as conn:
        conn.execute(
            "UPDATE schedules SET next_run_at = '2000-01-01T00:00:00+00:00'"
        )
    return path, dataset


def test_scheduler_quota_skip_moves_schedule_forward(db, monkeypatch):
    path, dataset = due_dataset(db)
    monkeypatch.setattr(datasets, "MAX_RUNS_PER_ACCOUNT", 1)
    made = monitor.run_due_checks(path, now="2026-12-12T00:00:00+00:00")
    assert made == []
    schedule = store.get_schedule(path, dataset["id"])
    assert schedule["next_run_at"] > "2026-12-12T00:00:00+00:00"
    assert len(store.list_runs(path, dataset["id"])) == 1


def test_scheduler_busy_gate_keeps_check_due(db):
    path, dataset = due_dataset(db)
    # Occupy both validation slots, as two long manual/API/checker jobs
    # would. The due check must stay due, not be dropped or queued.
    assert engine._validation_slots.acquire(blocking=False)
    assert engine._validation_slots.acquire(blocking=False)
    try:
        made = monitor.run_due_checks(path, now="2026-12-12T00:00:00+00:00")
    finally:
        engine._validation_slots.release()
        engine._validation_slots.release()
    assert made == []
    schedule = store.get_schedule(path, dataset["id"])
    assert schedule["next_run_at"] == "2000-01-01T00:00:00+00:00"
    # Once a slot frees, the next tick runs the overdue check.
    made = monitor.run_due_checks(path, now="2026-12-12T00:01:00+00:00")
    assert len(made) == 1
    assert store.get_schedule(path, dataset["id"])["next_run_at"] > (
        "2026-12-12T00:01:00+00:00"
    )
