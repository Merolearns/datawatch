"""Track TA pins: the purge-run bookkeeping read
moved from signing_purge_status into the
signing_purge_meta_read leaf. Written fresh for
this track; covers re-export identity, module
home, leaf isolation, pickle by leaf path
(standard API, protocol 2), read round trips,
and both patch directions.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import dbconn
import signing_purge_meta_read
import signing_purge_status
from signing_purge_meta_read import _read_purge_meta

NOW = datetime(2026, 12, 26, 12, 0, 0,
               tzinfo=timezone.utc)

DEFAULTS = {
    "last_run_at": None,
    "last_count": None,
    "run_started_at": None,
    "run_batches": 0,
    "run_purged": 0,
    "run_retries": 0,
    "run_progress_at": None,
    "last_interrupted_at": None,
    "last_interrupted_purged": None,
}


def _db(tmp_path, name="ta.db"):
    return str(tmp_path / name)


def _make_meta_table(db_path):
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE"
            " signing_overlap_purge_meta ("
            " id INTEGER PRIMARY KEY CHECK (id = 1),"
            " last_run_at TEXT,"
            " last_count INTEGER NOT NULL DEFAULT 0,"
            " run_started_at TEXT,"
            " run_batches INTEGER NOT NULL DEFAULT 0,"
            " run_purged INTEGER NOT NULL DEFAULT 0,"
            " run_retries INTEGER NOT NULL DEFAULT 0,"
            " run_token TEXT, run_progress_at TEXT,"
            " run_reset_date TEXT,"
            " last_interrupted_at TEXT,"
            " last_interrupted_purged INTEGER)")
        conn.commit()


def _insert_meta(db_path, **fields):
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO signing_overlap_purge_meta"
            f" (id, {cols}) VALUES (1, {marks})",
            tuple(fields.values()))
        conn.commit()


def _read(db_path):
    with dbconn.connect(db_path) as conn:
        return _read_purge_meta(conn)


def test_reexport_identity():
    assert signing_purge_status._read_purge_meta \
        is signing_purge_meta_read._read_purge_meta


def test_module_home():
    assert _read_purge_meta.__module__ == \
        "signing_purge_meta_read"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import signing_purge_meta_read\n"
        "assert 'signing_purge_status'"
        " not in sys.modules\n"
        "assert 'signing_purge' not in sys.modules\n"
        "assert 'signing' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(_read_purge_meta, protocol=2)
    assert pickle.loads(blob) is _read_purge_meta


def test_defaults_without_meta_table(tmp_path):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        conn.execute("CREATE TABLE other (id INTEGER)")
        conn.commit()
    assert _read(db_path) == DEFAULTS


def test_defaults_without_meta_row(tmp_path):
    db_path = _db(tmp_path)
    _make_meta_table(db_path)
    assert _read(db_path) == DEFAULTS


def test_full_row_round_trip(tmp_path):
    db_path = _db(tmp_path)
    _make_meta_table(db_path)
    _insert_meta(
        db_path,
        last_run_at="2026-12-25T10:00:00+00:00",
        last_count=7,
        run_started_at="2026-12-26T11:00:00+00:00",
        run_batches=3,
        run_purged=42,
        run_retries=1,
        run_progress_at="2026-12-26T11:30:00+00:00",
        last_interrupted_at="2026-12-24T09:00:00+00:00",
        last_interrupted_purged=5)
    assert _read(db_path) == {
        "last_run_at": "2026-12-25T10:00:00+00:00",
        "last_count": 7,
        "run_started_at": "2026-12-26T11:00:00+00:00",
        "run_batches": 3,
        "run_purged": 42,
        "run_retries": 1,
        "run_progress_at": "2026-12-26T11:30:00+00:00",
        "last_interrupted_at":
            "2026-12-24T09:00:00+00:00",
        "last_interrupted_purged": 5,
    }


def test_empty_last_run_stamp_clears_count(tmp_path):
    # The placeholder row a first in-flight run
    # inserts: an empty stamp is never a real
    # time, and the count clears with it.
    db_path = _db(tmp_path)
    _make_meta_table(db_path)
    _insert_meta(
        db_path,
        last_run_at="",
        last_count=9,
        run_started_at="2026-12-26T11:00:00+00:00")
    got = _read(db_path)
    assert got["last_run_at"] is None
    assert got["last_count"] is None
    assert got["run_started_at"] == \
        "2026-12-26T11:00:00+00:00"


def test_empty_stamps_read_as_none(tmp_path):
    db_path = _db(tmp_path)
    _make_meta_table(db_path)
    _insert_meta(
        db_path,
        last_run_at="2026-12-25T10:00:00+00:00",
        last_count=2,
        run_started_at="",
        run_progress_at="",
        last_interrupted_at="")
    got = _read(db_path)
    assert got["run_started_at"] is None
    assert got["run_progress_at"] is None
    assert got["last_interrupted_at"] is None
    assert got["last_count"] == 2


def _make_status_db(tmp_path):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE webhook_signing_secrets ("
            " id INTEGER PRIMARY KEY,"
            " previous_secret_enc TEXT,"
            " overlap_until TEXT)")
        conn.commit()
    _make_meta_table(db_path)
    return db_path


def test_status_read_flows_meta_through(tmp_path):
    db_path = _make_status_db(tmp_path)
    last_run = NOW - timedelta(hours=2)
    _insert_meta(
        db_path,
        last_run_at=last_run.isoformat(),
        last_count=4,
        last_interrupted_at="2026-12-24T09:00:00+00:00",
        last_interrupted_purged=3)
    status = signing_purge_status\
        .signing_overlap_purge_status(db_path, now=NOW)
    assert status["last_purge_at"] == \
        last_run.isoformat()
    assert status["last_purge_count"] == 4
    assert status["last_purge_age_seconds"] == 7200
    assert status["last_interrupted_at"] == \
        "2026-12-24T09:00:00+00:00"
    assert status["last_interrupted_purged"] == 3
    assert status["run_batches"] == 0
    assert status["in_progress"] is False


def test_status_none_without_signing_table(tmp_path):
    db_path = _db(tmp_path)
    _make_meta_table(db_path)
    assert signing_purge_status\
        .signing_overlap_purge_status(
            db_path, now=NOW) is None


def test_leaf_patch_governs_status_read(
        tmp_path, monkeypatch):
    db_path = _make_status_db(tmp_path)
    stub = dict(DEFAULTS)
    stub["last_run_at"] = (
        NOW - timedelta(hours=1)).isoformat()
    stub["last_count"] = 11
    monkeypatch.setattr(
        signing_purge_meta_read, "_read_purge_meta",
        lambda conn: dict(stub))
    status = signing_purge_status\
        .signing_overlap_purge_status(db_path, now=NOW)
    assert status["last_purge_count"] == 11
    assert status["last_purge_age_seconds"] == 3600


def test_resident_patch_does_not_reach_status_read(
        tmp_path, monkeypatch):
    db_path = _make_status_db(tmp_path)
    stub = dict(DEFAULTS)
    stub["last_count"] = 999
    monkeypatch.setattr(
        signing_purge_status, "_read_purge_meta",
        lambda conn: dict(stub))
    status = signing_purge_status\
        .signing_overlap_purge_status(db_path, now=NOW)
    assert status["last_purge_count"] is None
