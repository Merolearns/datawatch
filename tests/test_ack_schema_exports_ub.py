"""Track UB pins: the JZ schema binding group of the acks
facade lives in ack_schema_exports.py.

The leaf binds the identical _init_warning_acknowledgements
object from ack_schema, the canonical module; acks re-exports
it from the leaf and store keeps resolving it through acks.
Patch the body in ack_schema; patching the name on the leaf,
on acks, or on store replaces only that facade binding.
"""

import pickle
import subprocess
import sys

import ack_schema
import ack_schema_exports
import acks
import dbconn
import store

_FUNC = ack_schema._init_warning_acknowledgements

_EXPECTED_COLUMNS = [
    "id", "dataset_id", "contract_version_id", "column_name",
    "rule", "value", "note", "scope", "expires_at",
    "consumed_at", "consumed_run_id", "revoked_at",
    "created_by_user_id", "created_at", "observed_count",
    "ceiling", "expiry_alerted_at", "expired_alerted_at",
    "reactivated_alerted_at", "group_value",
    "last_matched_count", "last_matched_run_id",
    "rule_fingerprint", "observed_deviation",
    "deviation_bound", "deviation_bounds_by_group",
    "materiality_percent", "backfilled_at",
    "backfill_provisional_until", "backfill_confirmed_at",
    "backfill_declined_at", "review_deadline_at",
    "review_warned_at", "review_paused_alerted_at",
    "review_snoozed_at", "review_snooze_reason",
    "provisional_basis", "review_basis", "last_refill_at",
]

_EXPECTED_TABLES = {
    "warning_acknowledgements",
    "ack_matched_history",
    "ack_snapshot_history",
    "ack_refill_slots",
}


def test_leaf_binds_canonical_object():
    assert ack_schema_exports._init_warning_acknowledgements is _FUNC


def test_identity_chain_leaf_acks_store():
    assert ack_schema_exports._init_warning_acknowledgements is _FUNC
    assert acks._init_warning_acknowledgements is _FUNC
    assert store._init_warning_acknowledgements is _FUNC


def test_canonical_module_home():
    assert _FUNC.__module__ == "ack_schema"
    assert (
        ack_schema_exports._init_warning_acknowledgements.__module__
        == "ack_schema"
    )


def test_leaf_import_loads_neither_acks_nor_store():
    code = (
        "import sys\n"
        "import ack_schema_exports\n"
        "assert 'acks' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "assert ack_schema_exports._init_warning_acknowledgements"
        " is not None\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_import_orders_hold():
    for first in ("ack_schema", "ack_schema_exports", "acks", "store"):
        code = (
            f"import {first}\n"
            "import ack_schema, ack_schema_exports, acks, store\n"
            "f = ack_schema._init_warning_acknowledgements\n"
            "assert ack_schema_exports._init_warning_acknowledgements"
            " is f\n"
            "assert acks._init_warning_acknowledgements is f\n"
            "assert store._init_warning_acknowledgements is f\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, (first, result.stderr)


def test_pickle_by_canonical_path():
    blob = pickle.dumps(_FUNC, protocol=2)
    assert pickle.loads(blob) is _FUNC


def test_pickle_by_leaf_path_in_subprocess():
    code = (
        "import pickle\n"
        "import ack_schema_exports\n"
        "f = ack_schema_exports._init_warning_acknowledgements\n"
        "f.__module__ = 'ack_schema_exports'\n"
        "blob = pickle.dumps(f, protocol=2)\n"
        "assert pickle.loads(blob) is f\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def _schema_dump(conn):
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    columns = [
        row[1]
        for row in conn.execute(
            "PRAGMA table_info(warning_acknowledgements)"
        )
    ]
    return tables, columns


def test_round_trip_through_store_namespace():
    conn = dbconn.connect(":memory:")
    store._init_warning_acknowledgements(conn)
    tables, columns = _schema_dump(conn)
    assert _EXPECTED_TABLES <= tables
    assert columns == _EXPECTED_COLUMNS


def test_round_trip_idempotent_and_through_leaf():
    conn = dbconn.connect(":memory:")
    ack_schema_exports._init_warning_acknowledgements(conn)
    first = _schema_dump(conn)
    ack_schema_exports._init_warning_acknowledgements(conn)
    assert _schema_dump(conn) == first
    assert first[1] == _EXPECTED_COLUMNS


def test_genesis_binding_still_resolves_on_ack_schema():
    import ack_schema_genesis

    assert (
        ack_schema._backfill_snapshot_genesis
        is ack_schema_genesis._backfill_snapshot_genesis
    )


def test_patch_on_acks_does_not_rebind_store_or_leaf():
    sentinel = object()
    original = acks._init_warning_acknowledgements
    try:
        acks._init_warning_acknowledgements = sentinel
        assert store._init_warning_acknowledgements is _FUNC
        assert (
            ack_schema_exports._init_warning_acknowledgements is _FUNC
        )
    finally:
        acks._init_warning_acknowledgements = original


def test_patch_on_leaf_does_not_rebind_acks_or_store():
    sentinel = object()
    original = ack_schema_exports._init_warning_acknowledgements
    try:
        ack_schema_exports._init_warning_acknowledgements = sentinel
        assert acks._init_warning_acknowledgements is _FUNC
        assert store._init_warning_acknowledgements is _FUNC
    finally:
        ack_schema_exports._init_warning_acknowledgements = original
