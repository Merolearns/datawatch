"""Track PT pins: freshness evaluation lives in alerts_freshness.

alerts re-exports evaluate_freshness identically; the leaf keeps
the monitor logger name and resolves store/timeutil from their
canonical modules. Behavior round trip: a dataset past its
freshness deadline alerts once per local day, and the dedupe key
keeps a second evaluation the same day silent.
"""

import datetime
import inspect
import pickle
import subprocess
import sys

import alerts
import alerts_freshness
import store
import timeutil


def test_reexport_identity():
    assert alerts.evaluate_freshness is alerts_freshness.evaluate_freshness


def test_leaf_collaborators_are_canonical():
    assert alerts_freshness.store is store
    assert alerts_freshness.timeutil is timeutil


def test_leaf_logger_is_the_monitor_logger():
    assert alerts_freshness.logger is alerts.logger
    assert alerts_freshness.logger.name == "monitor"


def test_signature_preserved():
    params = list(inspect.signature(
        alerts_freshness.evaluate_freshness).parameters.values())
    assert [p.name for p in params] == [
        "db_path", "now", "dispatch_webhook", "dispatch_email_alert",
    ]
    assert params[1].default is None
    assert params[2].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[3].kind is inspect.Parameter.KEYWORD_ONLY


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import alerts_freshness\n"
        "assert 'alerts' not in sys.modules\n"
        "assert 'monitor' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(alerts_freshness.evaluate_freshness)
    assert pickle.loads(blob) is alerts_freshness.evaluate_freshness


def test_old_path_pickle_resolves_through_reexport():
    blob = b"calerts\nevaluate_freshness\n."
    assert pickle.loads(blob) is alerts_freshness.evaluate_freshness


def _seeded_db(tmp_path):
    db_path = str(tmp_path / "freshness.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "pt_user", "hash")
    contract = {"columns": [{"name": "id", "type": "integer"}]}
    dataset_id = store.create_dataset(db_path, user_id, "Daily file", contract)
    store.upsert_dataset_settings(db_path, dataset_id, {
        "freshness_time": "09:00",
        "freshness_utc_offset_minutes": 0,
    })
    return db_path, dataset_id


def test_freshness_round_trip_alerts_once_per_day(tmp_path):
    db_path, dataset_id = _seeded_db(tmp_path)
    webhooks, emails = [], []
    now = datetime.datetime(2027, 1, 10, 10, 0,
                            tzinfo=datetime.timezone.utc)
    created = alerts.evaluate_freshness(
        db_path, now=now,
        dispatch_webhook=lambda *a: webhooks.append(a),
        dispatch_email_alert=lambda *a: emails.append(a),
    )
    assert len(created) == 1
    alert = created[0]
    assert alert["dataset_id"] == dataset_id
    assert alert["run_id"] is None
    assert alert["rule"] == "freshness_missed"
    assert alert["message"] == (
        "No new data arrived by 09:00 UTC+00:00 on 2027-01-10."
    )
    assert len(webhooks) == 1
    assert len(emails) == 1
    again = alerts.evaluate_freshness(
        db_path, now=now,
        dispatch_webhook=lambda *a: webhooks.append(a),
        dispatch_email_alert=lambda *a: emails.append(a),
    )
    assert again == []
    assert len(webhooks) == 1
    assert len(emails) == 1


def test_freshness_before_deadline_stays_silent(tmp_path):
    db_path, _dataset_id = _seeded_db(tmp_path)
    early = datetime.datetime(2027, 1, 10, 8, 0,
                              tzinfo=datetime.timezone.utc)
    created = alerts_freshness.evaluate_freshness(
        db_path, now=early,
        dispatch_webhook=lambda *a: None,
        dispatch_email_alert=lambda *a: None,
    )
    assert created == []


def test_dispatchers_have_no_defaults():
    params = list(inspect.signature(
        alerts_freshness.evaluate_freshness).parameters.values())
    assert params[2].default is inspect.Parameter.empty
    assert params[3].default is inspect.Parameter.empty


def test_leaf_globals_are_the_canonical_objects():
    globals_ = alerts_freshness.evaluate_freshness.__globals__
    assert globals_["store"] is store
    assert globals_["timeutil"] is timeutil
    assert globals_["datetime"] is datetime
    assert globals_["logger"] is alerts.logger
    referenced = alerts_freshness.evaluate_freshness.__code__.co_names
    module_globals = {
        name for name in referenced if name in globals_
        and not name.startswith("__")
    }
    assert module_globals == {"store", "timeutil", "datetime", "logger"}


def test_next_day_alerts_again(tmp_path):
    db_path, dataset_id = _seeded_db(tmp_path)
    day_one = datetime.datetime(2027, 1, 10, 10, 0,
                                tzinfo=datetime.timezone.utc)
    day_two = datetime.datetime(2027, 1, 11, 10, 0,
                                tzinfo=datetime.timezone.utc)
    first = alerts_freshness.evaluate_freshness(
        db_path, now=day_one,
        dispatch_webhook=lambda *a: None,
        dispatch_email_alert=lambda *a: None,
    )
    second = alerts_freshness.evaluate_freshness(
        db_path, now=day_two,
        dispatch_webhook=lambda *a: None,
        dispatch_email_alert=lambda *a: None,
    )
    assert len(first) == 1
    assert len(second) == 1
    assert second[0]["dataset_id"] == dataset_id
    assert second[0]["message"].endswith("on 2027-01-11.")


def test_monitor_wrapper_reaches_leaf_with_monitor_dispatchers(
        tmp_path, monkeypatch):
    import monitor
    db_path, dataset_id = _seeded_db(tmp_path)
    webhooks, emails = [], []
    monkeypatch.setattr(
        monitor, "dispatch_webhook", lambda *a: webhooks.append(a))
    monkeypatch.setattr(
        monitor, "dispatch_email_alert", lambda *a: emails.append(a))
    now = datetime.datetime(2027, 1, 10, 10, 0,
                            tzinfo=datetime.timezone.utc)
    created = monitor.evaluate_freshness(db_path, now=now)
    assert len(created) == 1
    assert created[0]["dataset_id"] == dataset_id
    assert len(webhooks) == 1
    assert len(emails) == 1
