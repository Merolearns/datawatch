"""Track EH pins: one UTC timestamp helper set, formats preserved."""

import datetime
import glob
import os

import events
import health
import jobqueue
import pilot
import recurring
import store
import timeutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_utc_now_is_aware_utc():
    moment = timeutil.utc_now()
    assert moment.tzinfo is not None
    assert moment.utcoffset() == datetime.timedelta(0)


def test_utc_now_iso_stored_format():
    text = timeutil.utc_now_iso()
    assert text.endswith("+00:00")
    parsed = datetime.datetime.fromisoformat(text)
    assert parsed.utcoffset() == datetime.timedelta(0)


def test_iso_preserves_offset_and_microseconds():
    moment = datetime.datetime(
        2026, 12, 16, 12, 30, 5, 123456,
        tzinfo=datetime.timezone.utc)
    assert timeutil.iso(moment) == "2026-12-16T12:30:05.123456+00:00"
    assert jobqueue._iso(moment) == timeutil.iso(moment)


def test_parse_iso_naive_means_utc_and_bad_is_none():
    parsed = timeutil.parse_iso("2026-01-01T00:00:00")
    assert parsed == datetime.datetime(
        2026, 1, 1, tzinfo=datetime.timezone.utc)
    assert timeutil.parse_iso("") is None
    assert timeutil.parse_iso(None) is None
    assert timeutil.parse_iso("not a date") is None
    assert health._parse_iso("2026-01-01T00:00:00") == parsed


def test_parse_iso_keeps_explicit_offset():
    parsed = timeutil.parse_iso("2026-01-01T05:00:00+05:00")
    assert parsed.utcoffset() == datetime.timedelta(hours=5)


def test_legacy_helper_names_delegate():
    assert store._utc_now().endswith("+00:00")
    assert events.now().endswith("+00:00")
    for helper in (jobqueue._now, pilot._now, recurring._now):
        assert helper().utcoffset() == datetime.timedelta(0)


def test_no_direct_now_calls_in_app_modules():
    offenders = []
    for path in glob.glob(os.path.join(ROOT, "*.py")):
        if os.path.basename(path) == "timeutil.py":
            continue
        text = open(path).read()
        if "datetime.now(" in text or "datetime.datetime.now(" in text:
            offenders.append(os.path.basename(path))
    assert offenders == []
