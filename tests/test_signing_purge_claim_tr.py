"""Track TR pins: the signing purge ownership claim
recorder lives in signing_purge_claim.py and is
re-exported by signing_purge_meta, so the identity
chain (leaf is signing_purge_meta is signing_purge
is signing is store) holds, the collaborators and
the interrupted threshold stay on signing_purge_meta
and govern the claim through the module object at
call time, and the claim round trips behave exactly
as before the move.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dbconn
import signing
import signing_purge
import signing_purge_claim
import signing_purge_meta
import store

ROOT = Path(__file__).resolve().parent.parent
T0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
CLAIM = signing_purge_claim._record_signing_purge_start


def _db(tmp_path):
    return str(tmp_path / "claim.db")


def _row(db_path):
    with dbconn.connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM signing_overlap_purge_meta"
            " WHERE id = 1").fetchone()
    return dict(row) if row is not None else None


def _run_fresh(code, *args):
    proc = subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=ROOT, capture_output=True, text=True,
        timeout=120)
    assert proc.returncode == 0, proc.stderr
    return proc


def test_identity_every_hop():
    assert signing_purge_meta._record_signing_purge_start \
        is CLAIM
    assert signing_purge._record_signing_purge_start is CLAIM
    assert signing._record_signing_purge_start is CLAIM
    assert store._record_signing_purge_start is CLAIM


def test_module_home():
    assert CLAIM.__module__ == "signing_purge_claim"


def test_resident_recorders_stay_on_meta():
    for name in ("_record_signing_purge_progress",
                 "_record_signing_purge_run",
                 "_ensure_signing_purge_meta",
                 "_signing_moment"):
        fn = getattr(signing_purge_meta, name)
        assert fn.__module__ == "signing_purge_meta", name


def test_threshold_stays_resident_no_leaf_copy():
    assert signing_purge_meta \
        .SIGNING_PURGE_INTERRUPTED_SECONDS == 600
    assert "SIGNING_PURGE_INTERRUPTED_SECONDS" not in vars(
        signing_purge_claim)
    assert "_signing_moment" not in vars(signing_purge_claim)
    assert "_ensure_signing_purge_meta" not in vars(
        signing_purge_claim)


def test_leaf_import_loads_no_facades():
    code = (
        "import sys\n"
        "import signing_purge_claim\n"
        "assert 'signing_purge_meta' in sys.modules\n"
        "for name in ('signing_purge', 'signing',"
        " 'store'):\n"
        "    assert name not in sys.modules, name\n"
    )
    _run_fresh(code)


def test_import_order_meta_first():
    code = (
        "import signing_purge_meta\n"
        "import signing_purge_claim\n"
        "assert signing_purge_meta"
        "._record_signing_purge_start is"
        " signing_purge_claim"
        "._record_signing_purge_start\n"
    )
    _run_fresh(code)


def test_pickle_by_leaf_path():
    data = pickle.dumps(CLAIM, protocol=2)
    assert pickle.loads(data) is CLAIM


def test_old_path_pickle_resolves_through_reexport(
        tmp_path):
    target = str(tmp_path / "oldpath.pkl")
    writer = (
        "import pickle, sys\n"
        "import signing_purge_claim as leaf\n"
        "f = leaf._record_signing_purge_start\n"
        "f.__module__ = 'signing_purge_meta'\n"
        "with open(sys.argv[1], 'wb') as fh:\n"
        "    fh.write(pickle.dumps(f, protocol=2))\n"
    )
    _run_fresh(writer, target)
    reader = (
        "import pickle, sys\n"
        "import signing_purge_meta as meta\n"
        "with open(sys.argv[1], 'rb') as fh:\n"
        "    g = pickle.loads(fh.read())\n"
        "assert g is meta._record_signing_purge_start\n"
    )
    _run_fresh(reader, target)


def test_fresh_claim_round_trip(tmp_path):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        claim = CLAIM(conn, T0, False)
    token, base_batches, base_purged = claim
    assert len(token) == 16
    assert all(c in "0123456789abcdef" for c in token)
    assert (base_batches, base_purged) == (0, 0)
    row = _row(db_path)
    assert row["run_token"] == token
    assert row["run_started_at"] == T0.isoformat()
    assert row["run_progress_at"] == T0.isoformat()
    assert row["run_retries"] == 0
    assert row["run_reset_date"] == "2026-12-26"
    assert row["last_run_at"] == ""
    assert row["last_count"] == 0


def test_fresh_heartbeat_refuses_second_claim(tmp_path):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        assert CLAIM(conn, T0, False) is not None
        assert CLAIM(
            conn, T0 + timedelta(seconds=600),
            False) is None
        assert CLAIM(
            conn, T0 + timedelta(seconds=601),
            False) is not None


def test_stale_retry_claim_keeps_cumulative(tmp_path):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        token, _, _ = CLAIM(conn, T0, False)
        signing_purge_meta._record_signing_purge_progress(
            conn, token, 2, 5, T0 + timedelta(seconds=10))
        claim = CLAIM(
            conn, T0 + timedelta(seconds=700), True)
    token2, base_batches, base_purged = claim
    assert token2 != token
    assert (base_batches, base_purged) == (2, 5)
    row = _row(db_path)
    assert row["run_retries"] == 1
    assert row["run_batches"] == 2
    assert row["run_purged"] == 5
    assert row["last_interrupted_at"] == T0.isoformat()
    assert row["last_interrupted_purged"] == 5
    assert row["run_reset_date"] == "2026-12-26"


def test_bad_heartbeat_claim_proceeds(tmp_path):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        assert CLAIM(conn, T0, False) is not None
        conn.execute(
            "UPDATE signing_overlap_purge_meta SET"
            " run_progress_at = 'not-a-date'"
            " WHERE id = 1")
        claim = CLAIM(
            conn, T0 + timedelta(seconds=30), False)
    assert claim is not None


def test_threshold_patch_on_meta_governs_claim(
        tmp_path, monkeypatch):
    db_path = _db(tmp_path)
    with dbconn.connect(db_path) as conn:
        assert CLAIM(conn, T0, False) is not None
        monkeypatch.setattr(
            signing_purge_meta,
            "SIGNING_PURGE_INTERRUPTED_SECONDS", 10 ** 9)
        assert CLAIM(
            conn, T0 + timedelta(seconds=700),
            False) is None
        monkeypatch.undo()
        assert CLAIM(
            conn, T0 + timedelta(seconds=700),
            False) is not None


def test_signing_moment_patch_on_meta_governs_claim(
        tmp_path, monkeypatch):
    db_path = _db(tmp_path)
    calls = []
    original = signing_purge_meta._signing_moment

    def recording(value):
        calls.append(value)
        return original(value)

    with dbconn.connect(db_path) as conn:
        assert CLAIM(conn, T0, False) is not None
        monkeypatch.setattr(
            signing_purge_meta, "_signing_moment",
            recording)
        assert CLAIM(
            conn, T0 + timedelta(seconds=30),
            False) is None
    assert calls == [T0.isoformat()]


def test_ensure_patch_on_meta_governs_claim(
        tmp_path, monkeypatch):
    db_path = _db(tmp_path)
    calls = []
    original = signing_purge_meta._ensure_signing_purge_meta

    def recording(conn):
        calls.append(1)
        return original(conn)

    monkeypatch.setattr(
        signing_purge_meta, "_ensure_signing_purge_meta",
        recording)
    with dbconn.connect(db_path) as conn:
        assert CLAIM(conn, T0, False) is not None
    assert calls == [1]


def test_facade_patch_asymmetry(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        signing_purge_meta, "_record_signing_purge_start",
        sentinel)
    assert signing_purge_meta \
        ._record_signing_purge_start is sentinel
    assert CLAIM.__module__ == "signing_purge_claim"
    assert vars(signing_purge_claim)[
        "_record_signing_purge_start"] is not sentinel
    monkeypatch.undo()
    monkeypatch.setattr(
        signing_purge_claim, "_record_signing_purge_start",
        sentinel)
    assert signing_purge_meta \
        ._record_signing_purge_start is CLAIM
