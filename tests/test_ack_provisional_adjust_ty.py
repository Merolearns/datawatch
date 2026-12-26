"""Track TY: provisional adjust action extracted to a leaf.

The adjust body moved from ack_provisional.py into
ack_provisional_adjust.py behind a thin wrapper in the resident
module, which keeps the wrapper as the function's module home.
The leaf resolves every collaborator through the
ack_provisional module object at call time, so the resident
module's bindings stay the patch seams for the body.
"""

import datetime
import os
import pickle
import sqlite3
import subprocess
import sys
from decimal import Decimal

import ack_core
import ack_lifecycle
import ack_lifecycle_exports
import ack_provisional
import ack_provisional_adjust
import acks
import store
import store_init

NOW = datetime.datetime(2026, 6, 1)


def _seeded_db(tmp_path):
    db_path = str(tmp_path / "ty.db")
    store_init.init_db(db_path)
    user_id = store.create_user(db_path, "ty-probe", "hash")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO datasets (id, user_id, name, contract_json,"
        " created_at, workspace_id)"
        " VALUES (7, ?, 'ds', '{}', '2026-01-01T00:00:00', 3)",
        (user_id,),
    )
    conn.commit()
    conn.close()
    return db_path, user_id


def _seed_ack(db_path, rule="sum_equals", groups=None):
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM warning_acknowledgements")
    conn.execute(
        "INSERT INTO warning_acknowledgements (id, dataset_id,"
        " column_name, rule, scope, created_at, observed_count,"
        " ceiling, observed_deviation, deviation_bound,"
        " deviation_bounds_by_group, backfilled_at,"
        " backfill_provisional_until, provisional_basis)"
        " VALUES (11, 7, 'amount', ?, 'column',"
        " '2026-05-01T00:00:00', 4, 10, '3.5', '4.0', ?,"
        " '2026-05-02T00:00:00', '2026-07-01T00:00:00',"
        " 'basis-text')",
        (rule, groups),
    )
    conn.commit()
    conn.close()


def _ack_row(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM warning_acknowledgements WHERE id = 11"
    ).fetchone()
    conn.close()
    return dict(row)


def test_wrapper_identity_at_every_hop():
    wrapper = ack_provisional.adjust_backfill_acknowledgement
    assert ack_lifecycle.adjust_backfill_acknowledgement is wrapper
    assert (
        ack_lifecycle_exports.adjust_backfill_acknowledgement
        is wrapper
    )
    assert acks.adjust_backfill_acknowledgement is wrapper
    assert store.adjust_backfill_acknowledgement is wrapper


def test_module_homes():
    wrapper = ack_provisional.adjust_backfill_acknowledgement
    leaf_fn = ack_provisional_adjust.adjust_backfill_acknowledgement
    assert wrapper.__module__ == "ack_provisional"
    assert leaf_fn.__module__ == "ack_provisional_adjust"
    assert leaf_fn is not wrapper


def test_rollback_stays_resident():
    rollback = ack_provisional.rollback_backfill_acknowledgement
    assert rollback.__module__ == "ack_provisional"
    assert store.rollback_backfill_acknowledgement is rollback


def test_leaf_import_loads_no_facades():
    code = (
        "import sys\n"
        "import ack_provisional_adjust\n"
        "assert 'acks' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
        cwd=os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_leaf_first_import_order():
    code = (
        "import ack_provisional_adjust as leaf\n"
        "import ack_provisional as resident\n"
        "assert leaf.adjust_backfill_acknowledgement is not None\n"
        "assert resident.adjust_backfill_acknowledgement is not None\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
        cwd=os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_pickle_by_resident_path_round_trips_to_wrapper():
    wrapper = ack_provisional.adjust_backfill_acknowledgement
    restored = pickle.loads(pickle.dumps(wrapper, protocol=2))
    assert restored is wrapper


def test_pickle_by_leaf_path_round_trips_to_leaf():
    leaf_fn = ack_provisional_adjust.adjust_backfill_acknowledgement
    restored = pickle.loads(pickle.dumps(leaf_fn, protocol=2))
    assert restored is leaf_fn


def test_validation_refusals_exact(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    adjust = ack_provisional.adjust_backfill_acknowledgement
    _seed_ack(db_path)
    assert adjust(db_path, 11, 7, user_id, now=NOW) == (
        False,
        "Enter a ceiling, a deviation bound, or both to adjust "
        "the provisional limits.",
    )
    assert adjust(db_path, 11, 7, user_id, ceiling=0, now=NOW) == (
        False,
        "The ceiling must be a whole number between 1 and "
        "1,000,000.",
    )
    assert adjust(
        db_path, 11, 7, user_id, ceiling=True, now=NOW
    ) == (
        False,
        "The ceiling must be a whole number between 1 and "
        "1,000,000.",
    )
    assert adjust(
        db_path, 11, 7, user_id, deviation_bound="abc", now=NOW
    ) == (
        False,
        "The deviation bound must be a number above 0 and at "
        "most 1000000000000000.",
    )
    assert adjust(
        db_path, 11, 999, user_id, ceiling=5, now=NOW
    ) == (False, "Dataset not found.")


def test_adjust_ceiling_round_trip(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    _seed_ack(db_path)
    result = store.adjust_backfill_acknowledgement(
        db_path, 11, 7, user_id, ceiling=20, now=NOW
    )
    assert result == (True, None)
    row = _ack_row(db_path)
    assert row["ceiling"] == 20
    assert row["deviation_bound"] == "4.0"
    assert row["backfill_provisional_until"] is None
    assert row["backfill_confirmed_at"] == "2026-06-01T00:00:00"


def test_adjust_bound_caps_groups_but_never_raises(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    groups = ack_core._deviation_bounds_by_group_text({
        "g1": (Decimal("1.0"), Decimal("2.0")),
        "g2": (Decimal("0.5"), Decimal("9.0")),
    })
    _seed_ack(db_path, groups=groups)
    result = ack_provisional.adjust_backfill_acknowledgement(
        db_path, 11, 7, user_id, deviation_bound="3.0", now=NOW
    )
    assert result == (True, None)
    row = _ack_row(db_path)
    assert row["deviation_bound"] == "3"
    assert row["deviation_bounds_by_group"] == (
        '{"g1": {"observed": "1", "bound": "2"}, '
        '"g2": {"observed": "0.5", "bound": "3"}}'
    )


def test_adjust_bound_refused_for_non_numeric_rule(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    _seed_ack(db_path, rule="range")
    result = ack_provisional.adjust_backfill_acknowledgement(
        db_path, 11, 7, user_id, deviation_bound="3.0", now=NOW
    )
    assert result == (
        False,
        "That acknowledgement has no deviation bound to adjust.",
    )


def test_rollback_round_trip_still_resident(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    _seed_ack(db_path)
    result = store.rollback_backfill_acknowledgement(
        db_path, 11, 7, user_id, now=NOW
    )
    assert result == (True, None)
    row = _ack_row(db_path)
    assert row["ceiling"] is None
    assert row["deviation_bound"] is None
    assert row["backfill_declined_at"] == "2026-06-01T00:00:00"
    again = store.rollback_backfill_acknowledgement(
        db_path, 11, 7, user_id, now=NOW
    )
    assert again == (
        False,
        "That acknowledgement has no provisional recorded limits "
        "to review.",
    )


def test_resident_collaborator_patch_governs_body(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    _seed_ack(db_path)
    original = ack_provisional._provisional_ack
    ack_provisional._provisional_ack = (
        lambda conn, a, d, u, n: (None, None, "PATCHED-ERROR")
    )
    try:
        result = ack_provisional.adjust_backfill_acknowledgement(
            db_path, 11, 7, user_id, ceiling=5, now=NOW
        )
    finally:
        ack_provisional._provisional_ack = original
    assert result == (False, "PATCHED-ERROR")


def test_resident_limit_patch_governs_body(tmp_path):
    db_path, user_id = _seeded_db(tmp_path)
    _seed_ack(db_path)
    original = ack_provisional.MAX_ACK_CEILING
    ack_provisional.MAX_ACK_CEILING = 5
    try:
        result = ack_provisional.adjust_backfill_acknowledgement(
            db_path, 11, 7, user_id, ceiling=9, now=NOW
        )
    finally:
        ack_provisional.MAX_ACK_CEILING = original
    assert result == (
        False,
        "The ceiling must be a whole number between 1 and 5.",
    )


def test_leaf_patch_governs_wrapper():
    original = ack_provisional_adjust.adjust_backfill_acknowledgement
    ack_provisional_adjust.adjust_backfill_acknowledgement = (
        lambda *a, **k: (True, "LEAF-PATCHED")
    )
    try:
        result = ack_provisional.adjust_backfill_acknowledgement(
            "unused", 1, 2, 3, ceiling=5
        )
    finally:
        ack_provisional_adjust.adjust_backfill_acknowledgement = (
            original
        )
    assert result == (True, "LEAF-PATCHED")


def test_wrapper_patch_does_not_rebind_store():
    original = ack_provisional.adjust_backfill_acknowledgement
    ack_provisional.adjust_backfill_acknowledgement = (
        lambda *a, **k: (True, "WRAPPER-PATCHED")
    )
    try:
        assert (
            store.adjust_backfill_acknowledgement is original
        )
    finally:
        ack_provisional.adjust_backfill_acknowledgement = original
