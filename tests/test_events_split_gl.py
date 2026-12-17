"""Track GL pins: measurement schema slice lives in events_schema."""

import subprocess
import sys

import events
import events_schema

MOVED = [
    "STAGES", "SOURCES", "BUCKETS", "ENUMS", "SCHEMA",
    "bucket", "rows_bucket", "violations_bucket", "score_bucket",
    "delivery_bucket", "columns_bucket", "amount_bucket",
    "days_bucket", "slug", "sanitize", "anon_hash",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(events, name) is getattr(events_schema, name), name


def test_leaf_imports_without_events():
    code = (
        "import sys, events_schema; "
        "assert 'events' not in sys.modules; "
        "print(len(events_schema.SCHEMA))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert int(out.stdout.strip()) == len(events_schema.SCHEMA)


def test_sanitize_round_trip():
    clean = events_schema.sanitize(
        "checker_run_completed",
        {"file_type": "csv", "row_bucket": "2-10", "private": "drop me"},
    )
    assert clean == {"file_type": "csv", "row_bucket": "2-10"}
    try:
        events_schema.sanitize("private_event", {})
    except ValueError:
        pass
    else:
        raise AssertionError("unknown event must be refused")


def test_buckets_and_hash_round_trip():
    assert events_schema.rows_bucket(0) == "0"
    assert events_schema.score_bucket(100) == "100"
    assert events_schema.amount_bucket(500) == "1-999"
    assert events_schema.anon_hash(None) is None
    assert len(events_schema.anon_hash("x")) == 64
