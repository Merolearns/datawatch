"""Track SN pins: the contract run hook lives in events_contract_run.

The hook body moved verbatim out of events_record; events_record and
events re-export it. The leaf resolves record, result_properties,
days_bucket, and delivery_bucket through the events_record module
object at call time, so the pre-existing patch seams on
events_record keep governing the hook.
"""

import pickle
import sqlite3
import subprocess
import sys

import events
import events_contract_run
import events_record

RESULT = {"total_rows": 12, "violations": [], "score": 98.7}


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY, measurement_source TEXT);
        CREATE TABLE pilot_records (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE datasets (
            id INTEGER PRIMARY KEY,
            user_id INTEGER,
            measurement_repeat_3 INTEGER DEFAULT 0,
            measurement_delivery_count INTEGER DEFAULT 0,
            measurement_last_delivery_day TEXT,
            measurement_first_delivery_day TEXT
        );
        CREATE TABLE measurement_events (
            id INTEGER PRIMARY KEY,
            event_type TEXT,
            occurred_at TEXT,
            source TEXT,
            user_id INTEGER,
            anon_id_hash TEXT,
            dataset_id INTEGER,
            pilot_id INTEGER,
            properties_json TEXT
        );
        INSERT INTO users (id, measurement_source) VALUES (7, 'organic');
        INSERT INTO datasets (id, user_id) VALUES (3, 7);
        """
    )
    return conn


def _state(conn, dataset_id=3):
    return conn.execute(
        "SELECT measurement_repeat_3, measurement_delivery_count,"
        " measurement_first_delivery_day, measurement_last_delivery_day"
        " FROM datasets WHERE id=?",
        (dataset_id,),
    ).fetchone()


def _kinds(conn, dataset_id=3):
    return [
        row[0]
        for row in conn.execute(
            "SELECT event_type FROM measurement_events WHERE dataset_id=?"
            " ORDER BY id",
            (dataset_id,),
        )
    ]


def test_reexport_identity():
    assert events.contract_run is events_contract_run.contract_run
    assert events_record.contract_run is events_contract_run.contract_run


def test_module_home():
    assert events_contract_run.contract_run.__module__ == "events_contract_run"


def test_resident_bucket_bindings_are_the_schema_objects():
    import events_schema

    assert events_record.days_bucket is events_schema.days_bucket
    assert events_record.delivery_bucket is events_schema.delivery_bucket


def test_bucket_patches_on_events_record_govern_hook(monkeypatch):
    monkeypatch.setattr(events_record, "delivery_bucket", lambda n: "11+")
    monkeypatch.setattr(events_record, "days_bucket", lambda n: "91+")
    conn = _conn()
    for day in ("20", "21", "22"):
        events_contract_run.contract_run(
            conn, 3, RESULT, "manual", f"2026-12-{day}T10:00:00+00:00"
        )
    rows = conn.execute(
        "SELECT event_type, properties_json FROM measurement_events ORDER BY id"
    ).fetchall()
    import json

    run_props = json.loads(rows[0][1])
    assert run_props["delivery_index_bucket"] == "11+"
    repeat_props = json.loads(rows[-1][1])
    assert rows[-1][0] == "contract_repeat_3"
    assert repeat_props["days_from_first_bucket"] == "91+"


def test_import_order_leaf_first_subprocess():
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import events_contract_run, events_record, events; "
            "assert events.contract_run is events_contract_run.contract_run; "
            "print('ok')",
        ],
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == "ok", out.stderr


def test_import_order_resident_first_subprocess():
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import events_record, events_contract_run, events; "
            "assert events_record.contract_run is events_contract_run.contract_run; "
            "print('ok')",
        ],
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == "ok", out.stderr


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(events_contract_run.contract_run, protocol=2)
    assert pickle.loads(blob) is events_contract_run.contract_run


def test_pickle_via_resident_reference_resolves_to_leaf():
    blob = pickle.dumps(events_record.contract_run, protocol=2)
    assert pickle.loads(blob) is events_contract_run.contract_run


def test_old_path_pickle_resolves_through_reexport():
    fn = events_contract_run.contract_run
    original_module = fn.__module__
    fn.__module__ = "events_record"
    try:
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original_module
    assert pickle.loads(blob) is fn


def test_three_delivery_days_reach_repeat_3():
    conn = _conn()
    events_contract_run.contract_run(
        conn, 3, RESULT, "manual", "2026-12-20T10:00:00+00:00"
    )
    events_contract_run.contract_run(
        conn, 3, RESULT, "api", "2026-12-21T10:00:00+00:00"
    )
    state = _state(conn)
    assert state["measurement_delivery_count"] == 2
    assert state["measurement_repeat_3"] == 0
    events_contract_run.contract_run(
        conn, 3, RESULT, "url", "2026-12-22T10:00:00+00:00"
    )
    state = _state(conn)
    assert state["measurement_delivery_count"] == 3
    assert state["measurement_repeat_3"] == 1
    assert state["measurement_first_delivery_day"] == "2026-12-20"
    assert state["measurement_last_delivery_day"] == "2026-12-22"
    assert _kinds(conn) == [
        "contract_run",
        "contract_run",
        "contract_run",
        "contract_repeat_3",
    ]


def test_scheduled_and_same_day_runs_do_not_advance_delivery_count():
    conn = _conn()
    events_contract_run.contract_run(
        conn, 3, RESULT, "manual", "2026-12-20T10:00:00+00:00"
    )
    events_contract_run.contract_run(
        conn, 3, RESULT, "manual", "2026-12-20T18:30:00+00:00"
    )
    events_contract_run.contract_run(
        conn, 3, RESULT, "scheduled", "2026-12-21T10:00:00+00:00"
    )
    state = _state(conn)
    assert state["measurement_delivery_count"] == 1
    assert state["measurement_last_delivery_day"] == "2026-12-20"
    assert _kinds(conn) == ["contract_run", "contract_run", "contract_run"]


def test_run_source_mapping_and_buckets_recorded():
    conn = _conn()
    events_contract_run.contract_run(
        conn, 3, RESULT, "url_fetch", "2026-12-20T10:00:00+00:00"
    )
    row = conn.execute(
        "SELECT properties_json FROM measurement_events WHERE event_type='contract_run'"
    ).fetchone()
    props = __import__("json").loads(row[0])
    assert props["run_source"] == "fetch"
    assert props["row_bucket"] == events_record.result_properties(RESULT)["row_bucket"]


def test_unknown_dataset_is_a_quiet_no_op():
    conn = _conn()
    assert (
        events_contract_run.contract_run(
            conn, 999, RESULT, "manual", "2026-12-20T10:00:00+00:00"
        )
        is None
    )
    assert _kinds(conn, 999) == []


def test_record_patch_on_events_record_governs_hook(monkeypatch):
    seen = []

    def fake_record(conn, event_type, properties=None, **kwargs):
        seen.append(event_type)
        return 1

    monkeypatch.setattr(events_record, "record", fake_record)
    conn = _conn()
    events_contract_run.contract_run(
        conn, 3, RESULT, "manual", "2026-12-20T10:00:00+00:00"
    )
    assert seen == ["contract_run"]
    assert _kinds(conn) == []


def test_result_properties_patch_on_events_record_governs_hook(monkeypatch):
    monkeypatch.setattr(
        events_record, "result_properties", lambda result: {"row_bucket": "0"}
    )
    conn = _conn()
    events_contract_run.contract_run(
        conn, 3, RESULT, "manual", "2026-12-20T10:00:00+00:00"
    )
    row = conn.execute(
        "SELECT properties_json FROM measurement_events WHERE event_type='contract_run'"
    ).fetchone()
    props = __import__("json").loads(row[0])
    assert props["row_bucket"] == "0"
    assert "score_bucket" not in props


def test_leaf_attribute_patch_does_not_rebind_resident(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(events_contract_run, "contract_run", sentinel)
    assert events_record.contract_run is not sentinel
    assert events.contract_run is not sentinel
