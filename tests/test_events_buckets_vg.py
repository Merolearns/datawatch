"""Track VG pins: the bucket helpers live in events_buckets.

The eight bucket functions (bucket plus its seven named wrappers)
moved verbatim from events_schema into the events_buckets leaf.
events_schema re-exports them by import binding and events re-exports
them from events_schema, so identity holds at every hop. The leaf
reads the BUCKETS and ENUMS tables through the events_schema module
object at call time, so patching those tables on events_schema
governs the leaf bodies; patching a bucket name on events_schema or
on events replaces only that binding.
"""

import os
import pickle
import subprocess
import sys
from pathlib import Path

import events
import events_buckets
import events_pilot
import events_record
import events_schema

ROOT = Path(__file__).resolve().parent.parent
NAMES = (
    "bucket",
    "rows_bucket",
    "violations_bucket",
    "score_bucket",
    "delivery_bucket",
    "columns_bucket",
    "amount_bucket",
    "days_bucket",
)


def test_identity_at_every_hop():
    for name in NAMES:
        leaf = getattr(events_buckets, name)
        assert getattr(events_schema, name) is leaf
        assert getattr(events, name) is leaf


def test_identity_through_direct_importers():
    for name in (
        "rows_bucket",
        "violations_bucket",
        "score_bucket",
        "delivery_bucket",
        "days_bucket",
    ):
        assert getattr(events_record, name) is getattr(events_buckets, name)
    assert events_pilot.amount_bucket is events_buckets.amount_bucket


def test_module_homes():
    for name in NAMES:
        assert getattr(events_buckets, name).__module__ == "events_buckets"


def _run_fresh(code):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_leaf_import_loads_schema_but_not_events_or_store():
    out = _run_fresh(
        "import sys, events_buckets\n"
        "print('events' in sys.modules, 'store' in sys.modules, "
        "'events_schema' in sys.modules)\n"
    )
    assert out == "False False True"


def test_import_order_leaf_first():
    out = _run_fresh(
        "import events_buckets, events_schema\n"
        "print(events_schema.rows_bucket(11), events_buckets.days_bucket(31))\n"
    )
    assert out == "11-100 31-90"


def test_import_order_schema_first():
    out = _run_fresh(
        "import events_schema, events_buckets\n"
        "print(events_schema.rows_bucket(11), events_buckets.days_bucket(31))\n"
    )
    assert out == "11-100 31-90"


def test_pickle_by_leaf_path_protocol_2():
    for name in NAMES:
        fn = getattr(events_buckets, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def test_pickle_through_schema_binding_resolves_to_leaf():
    restored = pickle.loads(pickle.dumps(events_schema.rows_bucket, protocol=2))
    assert restored is events_buckets.rows_bucket


def test_generic_bucket_walk_and_fallback():
    labels = ("a", "b", "c", "d")
    assert events_buckets.bucket(0, [0, 3, 9], labels) == "a"
    assert events_buckets.bucket(3, [0, 3, 9], labels) == "b"
    assert events_buckets.bucket(5, [0, 3, 9], labels) == "c"
    assert events_buckets.bucket(10, [0, 3, 9], labels) == "d"


def test_rows_and_violations_boundaries():
    assert events_buckets.rows_bucket(0) == "0"
    assert events_buckets.rows_bucket(1) == "1"
    assert events_buckets.rows_bucket(2) == "2-10"
    assert events_buckets.rows_bucket(10) == "2-10"
    assert events_buckets.rows_bucket(11) == "11-100"
    assert events_buckets.rows_bucket(10001) == "10001+"
    assert events_buckets.violations_bucket(1000) == "101-1000"
    assert events_buckets.violations_bucket(1001) == "1001+"


def test_score_boundaries():
    assert events_buckets.score_bucket(0) == "0-49"
    assert events_buckets.score_bucket(49) == "0-49"
    assert events_buckets.score_bucket(50) == "50-79"
    assert events_buckets.score_bucket(80) == "80-89"
    assert events_buckets.score_bucket(90) == "90-94"
    assert events_buckets.score_bucket(95) == "95-99"
    assert events_buckets.score_bucket(99) == "95-99"
    assert events_buckets.score_bucket(100) == "100"


def test_delivery_columns_amount_days_boundaries():
    assert events_buckets.delivery_bucket(3) == "3"
    assert events_buckets.delivery_bucket(4) == "4-5"
    assert events_buckets.delivery_bucket(6) == "6-10"
    assert events_buckets.delivery_bucket(11) == "11+"
    assert events_buckets.columns_bucket(1) == "1"
    assert events_buckets.columns_bucket(5) == "2-5"
    assert events_buckets.columns_bucket(50) == "26-50"
    assert events_buckets.columns_bucket(51) == "51-100"
    assert events_buckets.columns_bucket(500) == "51-100"
    assert events_buckets.amount_bucket(0) == "0"
    assert events_buckets.amount_bucket(999) == "1-999"
    assert events_buckets.amount_bucket(1000) == "1000-4999"
    assert events_buckets.amount_bucket(24999) == "10000-24999"
    assert events_buckets.amount_bucket(25000) == "25000+"
    assert events_buckets.days_bucket(1) == "1"
    assert events_buckets.days_bucket(7) == "2-7"
    assert events_buckets.days_bucket(30) == "8-30"
    assert events_buckets.days_bucket(90) == "31-90"
    assert events_buckets.days_bucket(91) == "91+"


def test_patching_schema_tables_governs_leaf(monkeypatch):
    fake_buckets = dict(events_schema.BUCKETS)
    fake_buckets["row_bucket"] = ("X",) * 7
    monkeypatch.setattr(events_schema, "BUCKETS", fake_buckets)
    assert events_buckets.rows_bucket(0) == "X"
    assert events_schema.rows_bucket(0) == "X"
    fake_enums = dict(events_schema.ENUMS)
    fake_enums["column_count_bucket"] = ("Y",) * 6
    monkeypatch.setattr(events_schema, "ENUMS", fake_enums)
    assert events_buckets.columns_bucket(1) == "Y"


def test_patching_a_name_on_schema_replaces_only_that_binding(monkeypatch):
    original = events_buckets.rows_bucket
    monkeypatch.setattr(events_schema, "rows_bucket", lambda n: "fake")
    assert events_schema.rows_bucket(0) == "fake"
    assert events_buckets.rows_bucket is original
    assert events.rows_bucket is original
    assert events.rows_bucket(0) == "0"


def test_rebinding_leaf_name_does_not_rebind_schema(monkeypatch):
    monkeypatch.setattr(events_buckets, "rows_bucket", lambda n: "fake")
    assert events_buckets.rows_bucket(0) == "fake"
    assert events_schema.rows_bucket(0) == "0"


def test_leaf_internal_bucket_seam(monkeypatch):
    monkeypatch.setattr(events_buckets, "bucket", lambda v, b, labels: "seam")
    assert events_buckets.rows_bucket(5) == "seam"
    assert events_schema.rows_bucket(5) == "seam"
    monkeypatch.setattr(events_schema, "bucket", lambda v, b, labels: "nope")
    assert events_schema.rows_bucket(5) == "seam"


def test_resident_surface_untouched():
    assert events_schema.sanitize.__module__ == "events_schema"
    assert events.sanitize is events_schema.sanitize
    clean = events_schema.sanitize(
        "contract_run",
        {"run_source": "manual", "row_bucket": "2-10", "cell_value": "secret"},
    )
    assert clean == {"run_source": "manual", "row_bucket": "2-10"}
