"""Track RN pins: the pending-admissions backfill
transaction moved from webhook_hourly into the
webhook_hourly_backfill leaf, verbatim. webhook_hourly
re-exports _backfill_pending; the reserve path calls it
through the leaf module and passes its own
_hourly_scopes binding in at call time. Shared hourly
state (the guard lock, the hit dicts, the pending
backfill dict) stays resident in webhook_hourly and is
never rebound.
"""

import pickle
import subprocess
import sys
import time
from pathlib import Path

import webhook_admission
import webhook_guards
import webhook_hourly
import webhook_hourly_backfill
import webhook_hourly_store

REPO_ROOT = Path(__file__).resolve().parent.parent


def _guard_conn(db_path):
    return webhook_hourly_store._hourly_guard_conn(db_path)


def _scope_count(db_path, scope, guard_key):
    conn = _guard_conn(db_path)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM webhook_hourly_guard "
            "WHERE scope = ? AND guard_key = ?",
            (scope, guard_key)).fetchone()
        return row[0]
    finally:
        conn.close()


def test_reexport_identity():
    assert webhook_hourly._backfill_pending is (
        webhook_hourly_backfill._backfill_pending)


def test_module_home():
    assert webhook_hourly_backfill._backfill_pending.__module__ == (
        "webhook_hourly_backfill")


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import webhook_hourly_backfill\n"
        "assert 'webhook_hourly' not in sys.modules\n"
        "assert 'webhook_guards' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(REPO_ROOT),
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        webhook_hourly_backfill._backfill_pending, protocol=2)
    assert pickle.loads(blob) is (
        webhook_hourly_backfill._backfill_pending)


def test_old_path_pickle_resolves_through_reexport():
    blob = (b"\x80\x02cwebhook_hourly\n"
            b"_backfill_pending\n.")
    assert pickle.loads(blob) is (
        webhook_hourly_backfill._backfill_pending)


def test_shared_state_identity_unchanged():
    assert webhook_hourly._webhook_pending_backfill is (
        webhook_admission._webhook_pending_backfill)
    assert webhook_hourly._webhook_pending_backfill is (
        webhook_guards._webhook_pending_backfill)
    assert webhook_hourly._webhook_guard_lock is (
        webhook_admission._webhook_guard_lock)
    assert webhook_hourly._webhook_hits is (
        webhook_admission._webhook_hits)
    assert webhook_hourly._webhook_global_hits is (
        webhook_admission._webhook_global_hits)
    assert webhook_hourly._webhook_host_hits is (
        webhook_admission._webhook_host_hits)


def test_backfill_round_trip(tmp_path):
    db = str(tmp_path / "guard.db")
    now = time.time()
    pending = [(7, "hooks.example.com", now),
               (7, "hooks.example.com", now)]
    conn = _guard_conn(db)
    try:
        backfilled, remaining = (
            webhook_hourly_backfill._backfill_pending(
                conn, pending, now, webhook_hourly._hourly_scopes))
    finally:
        conn.close()
    assert backfilled is True
    assert remaining == pending
    assert _scope_count(db, "dataset", "7") == 2
    assert _scope_count(db, "global", "") == 2
    last = webhook_hourly_store.last_webhook_backfill(db)
    assert last is not None
    admissions, _when, expired, events, total = last
    assert (admissions, expired, events, total) == (2, 0, 1, 2)
    history = webhook_hourly_store.webhook_backfill_history(db)
    assert len(history) == 1
    assert history[0][0] == 2
    assert history[0][2] == 0


def test_backfill_dedup_second_call(tmp_path):
    db = str(tmp_path / "guard.db")
    now = time.time()
    pending = [(7, "hooks.example.com", now)]
    conn = _guard_conn(db)
    try:
        first = webhook_hourly_backfill._backfill_pending(
            conn, pending, now, webhook_hourly._hourly_scopes)
        second = webhook_hourly_backfill._backfill_pending(
            conn, list(pending), now,
            webhook_hourly._hourly_scopes)
    finally:
        conn.close()
    assert first[0] is True
    assert second == (True, [])
    assert _scope_count(db, "dataset", "7") == 1
    last = webhook_hourly_store.last_webhook_backfill(db)
    assert last[3] == 1
    assert last[4] == 1


def test_backfill_expired_only_writes_nothing(tmp_path):
    db = str(tmp_path / "guard.db")
    now = time.time()
    pending = [(7, "hooks.example.com", now - 7200)]
    conn = _guard_conn(db)
    try:
        backfilled, remaining = (
            webhook_hourly_backfill._backfill_pending(
                conn, pending, now, webhook_hourly._hourly_scopes))
    finally:
        conn.close()
    assert backfilled is True
    assert remaining == pending
    assert _scope_count(db, "dataset", "7") == 0
    assert webhook_hourly_store.last_webhook_backfill(db) is None


def test_backfill_mixed_expired_and_fresh(tmp_path):
    db = str(tmp_path / "guard.db")
    now = time.time()
    pending = [(7, "hooks.example.com", now - 7200),
               (8, "hooks.example.com", now)]
    conn = _guard_conn(db)
    try:
        backfilled, _remaining = (
            webhook_hourly_backfill._backfill_pending(
                conn, pending, now, webhook_hourly._hourly_scopes))
    finally:
        conn.close()
    assert backfilled is True
    assert _scope_count(db, "dataset", "7") == 0
    assert _scope_count(db, "dataset", "8") == 1
    last = webhook_hourly_store.last_webhook_backfill(db)
    assert last[0] == 1
    assert last[2] == 1


def _seed_pending(db, rows):
    webhook_hourly._webhook_pending_backfill[str(db)] = rows


def _clear_pending(db):
    webhook_hourly._webhook_pending_backfill.pop(str(db), None)


def test_reserve_end_to_end_backfills_pending(tmp_path):
    db = str(tmp_path / "guard.db")
    _seed_pending(db, [(9, "h.example", time.time())])
    try:
        result = webhook_hourly._hourly_reserve_persisted(
            db, 9, "h.example")
    finally:
        leftover = webhook_hourly._webhook_pending_backfill.get(
            str(db))
        _clear_pending(db)
    assert result is None
    assert not leftover
    # One backfilled admission plus the new reserve itself.
    assert _scope_count(db, "dataset", "9") == 2
    last = webhook_hourly_store.last_webhook_backfill(db)
    assert last[0] == 1


def test_leaf_patch_governs_reserve_path(tmp_path, monkeypatch):
    db = str(tmp_path / "guard.db")
    calls = []

    def spy(conn, pending, now, scopes_for):
        calls.append((pending, scopes_for))
        return True, []

    monkeypatch.setattr(
        webhook_hourly_backfill, "_backfill_pending", spy)
    _seed_pending(db, [(9, "h.example", time.time())])
    try:
        result = webhook_hourly._hourly_reserve_persisted(
            db, 9, "h.example")
    finally:
        _clear_pending(db)
    assert result is None
    assert len(calls) == 1
    assert calls[0][1] is webhook_hourly._hourly_scopes
    # The spy wrote nothing; only the new reserve landed.
    assert _scope_count(db, "dataset", "9") == 1


def test_hourly_reexport_patch_does_not_govern(
        tmp_path, monkeypatch):
    db = str(tmp_path / "guard.db")
    calls = []

    def spy(conn, pending, now, scopes_for):
        calls.append(pending)
        return True, []

    monkeypatch.setattr(webhook_hourly, "_backfill_pending", spy)
    _seed_pending(db, [(9, "h.example", time.time())])
    try:
        result = webhook_hourly._hourly_reserve_persisted(
            db, 9, "h.example")
    finally:
        _clear_pending(db)
    assert result is None
    assert calls == []
    # The real leaf backfill landed despite the facade patch.
    assert _scope_count(db, "dataset", "9") == 2


def test_scopes_patch_governs_backfill(tmp_path, monkeypatch):
    db = str(tmp_path / "guard.db")
    seen = []
    real_scopes = webhook_hourly._hourly_scopes

    def recording_scopes(dataset_id, host):
        seen.append((dataset_id, host))
        return real_scopes(dataset_id, host)

    monkeypatch.setattr(
        webhook_hourly, "_hourly_scopes", recording_scopes)
    _seed_pending(db, [(9, "h.example", time.time())])
    try:
        result = webhook_hourly._hourly_reserve_persisted(
            db, 9, "h.example")
    finally:
        _clear_pending(db)
    assert result is None
    # Once for the backfilled admission, once for the reserve.
    assert seen == [(9, "h.example"), (9, "h.example")]
    assert _scope_count(db, "dataset", "9") == 2
