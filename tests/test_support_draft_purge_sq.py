"""Track SQ pins: the expired-draft purge lives in
support_draft_purge.py, re-exported through support_routes
and pilot with identity, and behaves exactly as before.
"""

import datetime
import pickle
import subprocess
import sys

import pilot
import scheduler_purges
import support_draft_purge
import support_drafts
import support_routes
import support_schema


def _seed(db_path, rows):
    with support_schema._connect(db_path) as conn:
        for created_at, discarded_at in rows:
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at, discarded_at)"
                " VALUES (1, 1, 'reply', 'text', ?, ?)",
                (created_at, discarded_at))
        conn.commit()


def _remaining(db_path):
    with support_schema._connect(db_path) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM support_drafts").fetchone()[0]


def test_reexport_identity():
    assert support_routes.purge_expired_drafts is (
        support_draft_purge.purge_expired_drafts)


def test_pilot_identity():
    assert pilot.purge_expired_drafts is (
        support_draft_purge.purge_expired_drafts)


def test_module_home():
    assert support_draft_purge.purge_expired_drafts.__module__ == (
        "support_draft_purge")


def test_collaborator_identity():
    assert support_draft_purge._connect is support_schema._connect
    assert support_draft_purge._now is support_drafts._now
    assert support_draft_purge.DRAFT_MAX_AGE_DAYS == (
        support_routes.DRAFT_MAX_AGE_DAYS)
    assert support_draft_purge.DRAFT_UNDO_MINUTES == (
        support_routes.DRAFT_UNDO_MINUTES)


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import support_draft_purge\n"
        "assert 'support_routes' not in sys.modules\n"
        "assert 'pilot' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        support_draft_purge.purge_expired_drafts, protocol=2)
    assert pickle.loads(blob) is (
        support_draft_purge.purge_expired_drafts)


def test_old_path_pickle_resolves_through_reexport():
    fn = support_draft_purge.purge_expired_drafts
    original = fn.__module__
    try:
        fn.__module__ = "support_routes"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is fn


def test_purge_round_trip(tmp_path):
    db = str(tmp_path / "support.db")
    now = datetime.datetime(2026, 12, 24, 12, 0, 0)
    old_live = (now - datetime.timedelta(days=30)).isoformat()
    fresh_live = (now - datetime.timedelta(days=1)).isoformat()
    old_discarded = (now - datetime.timedelta(days=2)).isoformat()
    fresh_discarded = (now - datetime.timedelta(
        minutes=1)).isoformat()
    _seed(db, [
        (old_live, None),
        (fresh_live, None),
        (fresh_live, old_discarded),
        (fresh_live, fresh_discarded),
    ])
    deleted = support_draft_purge.purge_expired_drafts(db, now=now)
    assert deleted == 2
    assert _remaining(db) == 2


def test_purge_boundary_keeps_exact_cutoff(tmp_path):
    db = str(tmp_path / "support.db")
    now = datetime.datetime(2026, 12, 24, 12, 0, 0)
    cutoff = (now - datetime.timedelta(
        days=support_draft_purge.DRAFT_MAX_AGE_DAYS)).isoformat()
    just_past = (now - datetime.timedelta(
        days=support_draft_purge.DRAFT_MAX_AGE_DAYS,
        seconds=1)).isoformat()
    _seed(db, [(cutoff, None), (just_past, None)])
    deleted = support_draft_purge.purge_expired_drafts(db, now=now)
    assert deleted == 1
    assert _remaining(db) == 1


def test_purge_empty_database(tmp_path):
    db = str(tmp_path / "support.db")
    with support_schema._connect(db):
        pass
    assert support_draft_purge.purge_expired_drafts(db) == 0


def test_scheduler_wrapper_round_trip(tmp_path):
    db = str(tmp_path / "support.db")
    old = (support_draft_purge._now() - datetime.timedelta(
        days=30)).isoformat()
    _seed(db, [(old, None)])
    assert scheduler_purges.purge_support_drafts(db) == 1
    assert _remaining(db) == 0


def test_leaf_now_patch_governs(monkeypatch, tmp_path):
    db = str(tmp_path / "support.db")
    fresh = (support_draft_purge._now() - datetime.timedelta(
        days=1)).isoformat()
    _seed(db, [(fresh, None)])
    future = support_draft_purge._now() + datetime.timedelta(
        days=30)
    monkeypatch.setattr(support_draft_purge, "_now", lambda: future)
    assert support_draft_purge.purge_expired_drafts(db) == 1


def test_facade_patch_does_not_rebind_leaf(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        support_routes, "purge_expired_drafts", sentinel)
    assert support_routes.purge_expired_drafts is sentinel
    assert pilot.purge_expired_drafts is (
        support_draft_purge.purge_expired_drafts)


def test_leaf_patch_does_not_rebind_facade(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        support_draft_purge, "purge_expired_drafts", sentinel)
    assert support_routes.purge_expired_drafts is not sentinel
    assert pilot.purge_expired_drafts is not sentinel


def test_lazy_inbox_surface_unchanged():
    assert "admin_support" in dir(support_routes)
    assert support_routes.admin_support.__module__ == (
        "support_admin_list")
    assert support_routes.support.__module__ == (
        "support_user_routes")
