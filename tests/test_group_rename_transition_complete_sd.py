"""Track SD pins: transition completion leaf extraction.

_complete_group_rename_transition moved from group_rename_transitions
into group_rename_transition_complete; the resident module, the
group_rename facade, and store all re-export the one leaf object.
"""

import json
import os
import pickle
import subprocess
import sys
from datetime import datetime, timezone

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import audit
import dbconn
import engine
import group_rename
import group_rename_transition_complete as leaf
import group_rename_transitions as transitions
import store
import timeutil

FUNC = "_complete_group_rename_transition"


def _make_db(tmp_path):
    db = str(tmp_path / "sd.db")
    store.init_db(db)
    uid = store.create_user(db, "sd_user", "x" * 60)
    contract = {
        "columns": [{"name": "region", "type": "string"},
                    {"name": "city", "type": "string"}],
        "expected_lists": {"Locations": ["North", "South"]},
        "cross_rules": [
            {"kind": "group_unique", "column": "region",
             "group_by": "city", "expected_list": "Locations"},
        ],
    }
    did = store.create_dataset(db, uid, "SD Probe", contract)
    return db, uid, did


def _seed_transition(db, did, uid, old="North", new="South",
                     deliveries=1):
    with dbconn.connect(db) as conn:
        conn.execute(
            "INSERT INTO group_rename_transitions (dataset_id,"
            " list_name, rule_index, group_by, old_value, new_value,"
            " remaining_deliveries, expires_at, created_by_user_id,"
            " created_at) VALUES (?, 'Locations', 0, 'city', ?, ?,"
            " ?, NULL, ?, '2026-01-01T00:00:00Z')",
            (did, old, new, deliveries, uid),
        )


def _list_values(db, did):
    with dbconn.connect(db) as conn:
        row = conn.execute(
            "SELECT contract_json FROM datasets WHERE id = ?",
            (did,)).fetchone()
    return json.loads(row[0])["expected_lists"]["Locations"]


def test_reexport_identity_at_every_hop():
    assert getattr(transitions, FUNC) is getattr(leaf, FUNC)
    assert getattr(group_rename, FUNC) is getattr(leaf, FUNC)
    assert getattr(store, FUNC) is getattr(leaf, FUNC)


def test_module_home_is_leaf():
    assert getattr(leaf, FUNC).__module__ == (
        "group_rename_transition_complete")


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import group_rename_transition_complete\n"
        "bad = [m for m in ('group_rename_transitions',"
        " 'group_rename', 'store') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol2():
    func = getattr(leaf, FUNC)
    assert pickle.loads(pickle.dumps(func, protocol=2)) is func


def test_delivery_round_trip_drops_old_name(tmp_path):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid)
    assert len(store.list_group_rename_transitions(db, did)) == 1
    done = store.record_group_rename_delivery(db, did)
    assert done == [{
        "id": 1, "dataset_id": did, "dataset_name": "SD Probe",
        "dropped": True, "blocked": False, "reason": "deliveries",
    }]
    assert _list_values(db, did) == ["South"]
    assert store.list_group_rename_transitions(db, did) == []
    # Already completed: a second delivery completes nothing.
    assert store.record_group_rename_delivery(db, did) == []


def test_completion_without_both_names_drops_nothing(tmp_path):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid, old="North", new="East")
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1
    assert done[0]["dropped"] is False
    assert done[0]["blocked"] is False
    assert _list_values(db, did) == ["North", "South"]


def test_leaf_returns_none_for_missing_dataset(tmp_path):
    db, uid, did = _make_db(tmp_path)
    transition = {
        "id": 99, "dataset_id": did + 1000, "list_name": "Locations",
        "rule_index": 0, "old_value": "North", "new_value": "South",
        "created_by_user_id": uid,
    }
    with dbconn.connect(db) as conn:
        assert getattr(leaf, FUNC)(conn, transition, "deliveries") \
            is None


def test_patching_resident_name_governs_drivers(
        tmp_path, monkeypatch):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid)
    calls = []

    def fake(conn, transition, reason):
        calls.append((transition["id"], reason))
        return {"id": transition["id"], "dataset_id": did,
                "dataset_name": "SD Probe", "dropped": False,
                "blocked": False, "reason": reason}

    monkeypatch.setattr(transitions, FUNC, fake)
    done = store.record_group_rename_delivery(db, did)
    assert calls == [(1, "deliveries")]
    assert len(done) == 1


def test_patching_leaf_does_not_govern_drivers(
        tmp_path, monkeypatch):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid)
    monkeypatch.setattr(
        leaf, FUNC, lambda *a: (_ for _ in ()).throw(
            AssertionError("leaf patch reached the driver")))
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1 and done[0]["dropped"] is True
    assert _list_values(db, did) == ["South"]


def _version_count(db, did):
    with dbconn.connect(db) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM contract_versions"
            " WHERE dataset_id = ?", (did,)).fetchone()[0]


def test_blocked_when_edited_contract_fails_validation(tmp_path):
    db, uid, did = _make_db(tmp_path)
    # Corrupt the stored contract so re-validation after the drop
    # fails: a rule referencing an unknown column.
    with dbconn.connect(db) as conn:
        row = conn.execute(
            "SELECT contract_json, current_contract_version_id"
            " FROM datasets WHERE id = ?", (did,)).fetchone()
        contract = json.loads(row[0])
        version_before = row[1]
        contract["cross_rules"].append(
            {"kind": "compare", "left": "nope", "right": "region"})
        conn.execute(
            "UPDATE datasets SET contract_json = ? WHERE id = ?",
            (json.dumps(contract), did))
    _seed_transition(db, did, uid)
    versions_before = _version_count(db, did)
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1
    assert done[0]["dropped"] is False
    assert done[0]["blocked"] is True
    # Nothing persisted: list intact, no new version, pointer same.
    assert _list_values(db, did) == ["North", "South"]
    assert _version_count(db, did) == versions_before
    with dbconn.connect(db) as conn:
        row = conn.execute(
            "SELECT current_contract_version_id FROM datasets"
            " WHERE id = ?", (did,)).fetchone()
        trow = conn.execute(
            "SELECT completed_at, completion_reason"
            " FROM group_rename_transitions WHERE id = 1").fetchone()
    assert row[0] == version_before
    assert trow[0] is not None and trow[1] == "blocked"


def test_embedded_rule_list_round_trip(tmp_path):
    db = str(tmp_path / "sd_embedded.db")
    store.init_db(db)
    uid = store.create_user(db, "sd_embedded", "x" * 60)
    contract = {
        "columns": [{"name": "region", "type": "string"},
                    {"name": "city", "type": "string"}],
        "cross_rules": [
            {"kind": "group_unique", "column": "region",
             "group_by": "city",
             "expected_groups": ["North", "South"]},
        ],
    }
    did = store.create_dataset(db, uid, "SD Embedded", contract)
    with dbconn.connect(db) as conn:
        conn.execute(
            "INSERT INTO group_rename_transitions (dataset_id,"
            " list_name, rule_index, group_by, old_value, new_value,"
            " remaining_deliveries, expires_at, created_by_user_id,"
            " created_at) VALUES (?, '', 0, 'city', 'North',"
            " 'South', 1, NULL, ?, '2026-01-01T00:00:00Z')",
            (did, uid))
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1 and done[0]["dropped"] is True
    with dbconn.connect(db) as conn:
        row = conn.execute(
            "SELECT contract_json FROM datasets WHERE id = ?",
            (did,)).fetchone()
    groups = json.loads(row[0])["cross_rules"][0]["expected_groups"]
    assert groups == ["South"]


def test_no_drop_when_old_name_missing(tmp_path):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid, old="East", new="South")
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1
    assert done[0]["dropped"] is False
    assert done[0]["blocked"] is False
    assert _list_values(db, did) == ["North", "South"]


def test_direct_repeat_invocation_completes_exactly_once(tmp_path):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid)
    transition = {
        "id": 1, "dataset_id": did, "list_name": "Locations",
        "rule_index": 0, "old_value": "North", "new_value": "South",
        "created_by_user_id": uid,
    }
    with dbconn.connect(db) as conn:
        first = getattr(leaf, FUNC)(conn, transition, "deliveries")
    assert first is not None and first["dropped"] is True
    versions = _version_count(db, did)
    with dbconn.connect(db) as conn:
        second = getattr(leaf, FUNC)(conn, transition, "deliveries")
    # Guard miss: no summary, no second version, list untouched.
    assert second is None
    assert _version_count(db, did) == versions
    assert _list_values(db, did) == ["South"]


def test_leaf_global_bindings_are_the_canonical_objects():
    assert leaf._audit is audit._audit
    assert leaf.engine is engine
    assert leaf._utc_now is timeutil.utc_now_iso
    assert leaf.json is json


def test_patching_leaf_audit_governs_completion(
        tmp_path, monkeypatch):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid)
    audits = []
    monkeypatch.setattr(leaf, "_audit", lambda *a, **k: audits.append(a))
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1 and done[0]["dropped"] is True
    assert len(audits) == 1


def test_patching_leaf_engine_validation_blocks_completion(
        tmp_path, monkeypatch):
    db, uid, did = _make_db(tmp_path)
    _seed_transition(db, did, uid)

    def raiser(contract, name=None):
        raise ValueError("nope")

    monkeypatch.setattr(leaf.engine, "validate_contract", raiser)
    done = store.record_group_rename_delivery(db, did)
    assert len(done) == 1
    assert done[0]["blocked"] is True
    assert done[0]["dropped"] is False
    assert _list_values(db, did) == ["North", "South"]


def test_old_path_pickle_resolves_through_reexport():
    func = getattr(leaf, FUNC)
    original = func.__module__
    try:
        func.__module__ = "group_rename_transitions"
        blob = pickle.dumps(func, protocol=2)
    finally:
        func.__module__ = original
    assert pickle.loads(blob) is func


def test_expiry_driver_round_trip(tmp_path):
    db, uid, did = _make_db(tmp_path)
    with dbconn.connect(db) as conn:
        conn.execute(
            "INSERT INTO group_rename_transitions (dataset_id,"
            " list_name, rule_index, group_by, old_value, new_value,"
            " remaining_deliveries, expires_at, created_by_user_id,"
            " created_at) VALUES (?, 'Locations', 0, 'city',"
            " 'North', 'South', NULL, '2026-01-02T00:00:00Z', ?,"
            " '2026-01-01T00:00:00Z')", (did, uid))
    done = store.expire_group_rename_transitions(
        db, now=datetime(2026, 1, 3, tzinfo=timezone.utc))
    assert len(done) == 1
    assert done[0]["dropped"] is True
    assert done[0]["reason"] == "days"
    assert _list_values(db, did) == ["South"]
