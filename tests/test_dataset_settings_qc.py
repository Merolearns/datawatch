"""Track QC pins: dataset settings storage lives in dataset_settings.

The settings group (SETTINGS_FIELDS, get_dataset_settings,
upsert_dataset_settings, list_freshness_settings) moved from
users_settings into the dataset_settings leaf. users_settings and
store re-export the identical objects, and stored values round trip
exactly as before the move.
"""

import pickle
import subprocess
import sys

import dataset_settings
import dbconn
import store
import users_settings

MOVED = (
    "SETTINGS_FIELDS",
    "get_dataset_settings",
    "upsert_dataset_settings",
    "list_freshness_settings",
)


def test_reexport_identity():
    for name in MOVED:
        assert getattr(users_settings, name) is getattr(dataset_settings, name)
        assert getattr(store, name) is getattr(dataset_settings, name)


def test_settings_fields_exact():
    assert dataset_settings.SETTINGS_FIELDS == (
        "source_url",
        "source_header_name",
        "source_header_value",
        "source_header_host",
        "webhook_url",
        "freshness_time",
        "freshness_utc_offset_minutes",
        "row_count_change_pct",
        "email_alerts",
        "expected_interval_days",
    )


def test_leaf_does_not_import_users_settings():
    code = (
        "import sys; import dataset_settings;"
        " assert 'users_settings' not in sys.modules;"
        " assert 'store' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(dataset_settings.get_dataset_settings)
    assert b"dataset_settings" in blob
    assert pickle.loads(blob) is dataset_settings.get_dataset_settings


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cusers_settings\nget_dataset_settings\n."
    assert pickle.loads(blob) is dataset_settings.get_dataset_settings
    blob = b"cstore\nupsert_dataset_settings\n."
    assert pickle.loads(blob) is dataset_settings.upsert_dataset_settings


def _seeded_db(tmp_path):
    db_path = str(tmp_path / "qc.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "qc_user", "hash")
    with dbconn.connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO datasets (user_id, name, contract_json, created_at)"
            " VALUES (?, ?, ?, ?)",
            (user_id, "qc dataset", "{}", "2026-01-01T00:00:00+00:00"),
        )
        dataset_id = cur.lastrowid
    return db_path, dataset_id


def test_settings_defaults_round_trip(tmp_path):
    db_path, dataset_id = _seeded_db(tmp_path)
    result = store.get_dataset_settings(db_path, dataset_id)
    assert result["email_alerts"] == 0
    for field in dataset_settings.SETTINGS_FIELDS:
        if field != "email_alerts":
            assert result[field] is None


def test_settings_upsert_round_trip(tmp_path):
    db_path, dataset_id = _seeded_db(tmp_path)
    store.upsert_dataset_settings(
        db_path,
        dataset_id,
        {
            "source_url": "https://example.com/feed.csv",
            "freshness_time": "09:30",
            "freshness_utc_offset_minutes": -300,
            "row_count_change_pct": 12.5,
            "email_alerts": True,
            "expected_interval_days": 7,
        },
    )
    result = store.get_dataset_settings(db_path, dataset_id)
    assert result["source_url"] == "https://example.com/feed.csv"
    assert result["freshness_time"] == "09:30"
    assert result["freshness_utc_offset_minutes"] == -300
    assert result["row_count_change_pct"] == 12.5
    assert result["email_alerts"] == 1
    assert result["expected_interval_days"] == 7
    # A second upsert overwrites in place and clears unset fields.
    store.upsert_dataset_settings(db_path, dataset_id, {"email_alerts": 0})
    result = store.get_dataset_settings(db_path, dataset_id)
    assert result["source_url"] is None
    assert result["email_alerts"] == 0


def test_list_freshness_settings_round_trip(tmp_path):
    db_path, dataset_id = _seeded_db(tmp_path)
    assert store.list_freshness_settings(db_path) == []
    store.upsert_dataset_settings(
        db_path, dataset_id, {"freshness_time": "08:00"}
    )
    rows = store.list_freshness_settings(db_path)
    assert len(rows) == 1
    assert rows[0]["dataset_id"] == dataset_id
    assert rows[0]["freshness_time"] == "08:00"
    assert rows[0]["name"] == "qc dataset"
