"""Track RZ pins: schedule field parsing leaf (recurring_schedule_fields).

The freshness deadline, UTC offset, expected interval, and
row-count change parsing moved out of the recurring_settings view
into recurring_schedule_fields.apply_schedule_fields. These pins
hold the identity chain, the exact error messages, the field
round trips, and the patch seams in both directions.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import pytest
from flask import Flask, g, session

import recurring
import recurring_schedule_fields
import recurring_settings
import store
from recurring_schedule_fields import _TIME_RE, apply_schedule_fields

ROOT = Path(__file__).resolve().parent.parent


def test_time_re_identity_across_chain():
    assert recurring_settings._TIME_RE is _TIME_RE
    assert recurring._TIME_RE is _TIME_RE
    assert recurring_settings._TIME_RE is recurring_schedule_fields._TIME_RE


def test_apply_module_home():
    assert apply_schedule_fields.__module__ == "recurring_schedule_fields"
    assert recurring_schedule_fields.apply_schedule_fields is apply_schedule_fields


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import recurring_schedule_fields\n"
        "assert 'recurring_settings' not in sys.modules\n"
        "assert 'recurring' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(apply_schedule_fields, protocol=2)
    assert pickle.loads(blob) is apply_schedule_fields
    blob = pickle.dumps(_TIME_RE, protocol=2)
    assert pickle.loads(blob).pattern == _TIME_RE.pattern


def test_global_pickle_paths_resolve_to_same_pattern():
    leaf_blob = b"crecurring_schedule_fields\n_TIME_RE\n."
    old_blob = b"crecurring_settings\n_TIME_RE\n."
    assert pickle.loads(leaf_blob) is _TIME_RE
    assert pickle.loads(old_blob) is _TIME_RE


def test_round_trip_all_valid():
    settings = {}
    form = {
        "freshness_time": "07:30",
        "freshness_utc_offset_minutes": "-480",
        "expected_interval_days": "7",
        "row_count_change_pct": "12.5",
    }
    assert apply_schedule_fields(form, settings) is None
    assert settings == {
        "freshness_time": "07:30",
        "freshness_utc_offset_minutes": -480,
        "expected_interval_days": 7,
        "row_count_change_pct": 12.5,
    }


def test_round_trip_all_blank():
    settings = {}
    assert apply_schedule_fields({}, settings) is None
    assert settings == {
        "freshness_time": None,
        "freshness_utc_offset_minutes": None,
        "expected_interval_days": None,
        "row_count_change_pct": None,
    }


def test_bad_freshness_time_message_and_no_mutation():
    settings = {}
    form = {"freshness_time": "24:00"}
    assert apply_schedule_fields(form, settings) == (
        "Delivery deadline must be HH:MM (24-hour).")
    assert "freshness_time" not in settings


def test_offset_bounds():
    for raw, expected in (("-720", -720), ("840", 840), ("0", 0)):
        settings = {}
        form = {"freshness_utc_offset_minutes": raw}
        assert apply_schedule_fields(form, settings) is None
        assert settings["freshness_utc_offset_minutes"] == expected


def test_offset_invalid():
    for raw in ("841", "-721", "abc", "1.5"):
        settings = {}
        form = {"freshness_utc_offset_minutes": raw}
        assert apply_schedule_fields(form, settings) == (
            "UTC offset must be whole minutes from -720 to 840.")
        assert settings["freshness_utc_offset_minutes"] is None


def test_interval_invalid_and_message():
    expected = (
        "Expected interval must be whole days from 1 "
        f"to {store.MAX_EXPECTED_INTERVAL_DAYS}, or blank.")
    for raw in ("0", "abc", str(store.MAX_EXPECTED_INTERVAL_DAYS + 1)):
        settings = {}
        form = {"expected_interval_days": raw}
        assert apply_schedule_fields(form, settings) == expected
        assert settings["expected_interval_days"] is None
    settings = {}
    form = {"expected_interval_days": str(store.MAX_EXPECTED_INTERVAL_DAYS)}
    assert apply_schedule_fields(form, settings) is None
    assert settings["expected_interval_days"] == store.MAX_EXPECTED_INTERVAL_DAYS


def test_pct_invalid_and_bounds():
    for raw in ("abc", "-1", "1000.1"):
        settings = {}
        form = {"row_count_change_pct": raw}
        assert apply_schedule_fields(form, settings) == (
            "Row count change must be a number from 0 to 1000.")
        assert settings["row_count_change_pct"] is None
    for raw, expected in (("0", 0.0), ("1000", 1000.0)):
        settings = {}
        form = {"row_count_change_pct": raw}
        assert apply_schedule_fields(form, settings) is None
        assert settings["row_count_change_pct"] == expected


def test_first_error_wins():
    settings = {}
    form = {"freshness_time": "9am", "row_count_change_pct": "abc"}
    assert apply_schedule_fields(form, settings) == (
        "Delivery deadline must be HH:MM (24-hour).")


def _settings_stub():
    return {
        "webhook_url": None,
        "source_url": None,
        "source_header_name": None,
        "source_header_value": None,
        "source_header_host": None,
        "email_alerts": 0,
    }


def _run_settings_view(monkeypatch, form):
    app = Flask(__name__)
    app.secret_key = "rz-pin"
    app.config["DB_PATH"] = "unused-by-rz-pins"

    def dataset_detail(dataset_id):
        return "PAGE"

    app.add_url_rule("/datasets/<int:dataset_id>",
                     endpoint="dataset_detail", view_func=dataset_detail)
    monkeypatch.setattr(recurring_settings, "_owned_dataset",
                        lambda dataset_id: None)
    monkeypatch.setattr(store, "get_dataset_settings",
                        lambda db, dataset_id: _settings_stub())
    with app.test_request_context("/submit", method="POST", data=form):
        session["user_id"] = 1
        result = recurring_settings.recurring_settings(dataset_id=5)
        return result, g.get("recurring_error")


def test_view_resolves_leaf_through_module_object(monkeypatch):
    monkeypatch.setattr(recurring_schedule_fields, "apply_schedule_fields",
                        lambda form, settings: "sentinel schedule error")
    (body, status), error = _run_settings_view(monkeypatch, {})
    assert status == 400
    assert body == "PAGE"
    assert error == "sentinel schedule error"


def test_view_ignores_facade_attribute(monkeypatch):
    monkeypatch.setattr(recurring_settings, "apply_schedule_fields",
                        lambda form, settings: None, raising=False)
    (body, status), error = _run_settings_view(
        monkeypatch, {"freshness_time": "24:00"})
    assert status == 400
    assert error == "Delivery deadline must be HH:MM (24-hour)."


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
