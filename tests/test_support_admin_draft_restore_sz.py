"""Track SZ pins: the draft restore view body lives in
support_admin_draft_restore; support_admin_drafts keeps the
registered wrapper under the original name.

The pins cover the re-export identity chain, both module
homes, collaborator identity, pickle by both paths, the
delegation seam in both directions, and real round trips of
the restore flow on a seeded database with stamps relative
to now.
"""

import pickle
import subprocess
import sys
from datetime import timedelta

import pytest
from flask import Flask, session

import support_admin_draft_restore as leaf
import support_admin_drafts as resident
import support_inbox
import support_route_guards
import support_routes
import support_schema
import timeutil


def test_wrapper_and_leaf_are_distinct():
    assert (resident.admin_support_draft_restore
            is not leaf.admin_support_draft_restore)


def test_module_homes():
    assert (resident.admin_support_draft_restore.__module__
            == "support_admin_drafts")
    assert (leaf.admin_support_draft_restore.__module__
            == "support_admin_draft_restore")


def test_inbox_reexport_is_the_wrapper():
    assert (support_inbox.admin_support_draft_restore
            is resident.admin_support_draft_restore)


def test_collaborator_identity():
    for name in ("_connect", "_db", "_park_both_kinds",
                 "_flash_restore_focus", "_form_draft_id",
                 "_next_draft_stamp", "_cap_discarded"):
        assert getattr(leaf, name) is getattr(
            support_routes, name), name
    assert leaf._admin_back is resident._admin_back
    assert (leaf.DRAFT_VERSION_CAP
            == support_routes.DRAFT_VERSION_CAP)


def test_leaf_imports_first_in_subprocess():
    code = (
        "import support_admin_draft_restore as leaf;"
        "import support_admin_drafts as resident;"
        "assert leaf._admin_back is resident._admin_back;"
        "print('ok')")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout


def test_resident_imports_first_in_subprocess():
    code = (
        "import support_admin_drafts as resident;"
        "import support_admin_draft_restore as leaf;"
        "assert leaf._admin_back is resident._admin_back;"
        "assert (resident.admin_support_draft_restore"
        " is not leaf.admin_support_draft_restore);"
        "print('ok')")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout


def test_pickle_by_leaf_path():
    f = pickle.loads(pickle.dumps(
        leaf.admin_support_draft_restore, protocol=2))
    assert f is leaf.admin_support_draft_restore


def test_pickle_by_wrapper_path():
    f = pickle.loads(pickle.dumps(
        resident.admin_support_draft_restore, protocol=2))
    assert f is resident.admin_support_draft_restore


def _seed_db(tmp_path):
    db_path = str(tmp_path / "support.db")
    now = timeutil.utc_now()
    with support_schema._connect(db_path) as conn:
        def add(body, age_days, discarded=False):
            cur = conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at, discarded_at)"
                " VALUES (7, 42, 'reply', ?, ?, ?)",
                (body,
                 (now - timedelta(days=age_days)).isoformat(),
                 (now - timedelta(days=age_days)).isoformat()
                 if discarded else None))
            return cur.lastrowid
        older = add("older version text", 2)
        newer = add("newer version text", 1)
        gone = add("discarded version text", 3, discarded=True)
        conn.commit()
    return db_path, older, newer, gone


def _app(db_path):
    app = Flask(__name__)
    app.secret_key = "sz-pins"
    app.config["DB_PATH"] = db_path
    app.add_url_rule(
        "/admin/support", endpoint="pilot.admin_support",
        view_func=lambda: "")
    return app


def _restore(app, message_id, form):
    with app.test_request_context(
            "/restore", method="POST", data=form):
        session["user_id"] = 7
        resp = leaf.admin_support_draft_restore(message_id)
        flash = session.get("support_restore_focus")
    return resp, flash


def test_restore_round_trip(tmp_path):
    db_path, older, newer, _gone = _seed_db(tmp_path)
    app = _app(db_path)
    resp, flash = _restore(
        app, 42, {"kind": "reply", "draft_id": str(older)})
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert "done=draft_restored" in location
    assert "focus_nonce=" in location
    assert flash is not None
    assert flash["draft_id"] == older
    assert flash["message_id"] == 42
    with support_schema._connect(db_path) as conn:
        rows = {
            r["id"]: r for r in conn.execute(
                "SELECT id, created_at, discarded_at"
                " FROM support_drafts").fetchall()}
    # The picked version became the newest; the version it
    # replaced stays live and listed.
    assert rows[older]["created_at"] > rows[newer]["created_at"]
    assert rows[older]["discarded_at"] is None
    assert rows[newer]["discarded_at"] is None


def test_restore_discarded_is_gone(tmp_path):
    db_path, _older, _newer, gone = _seed_db(tmp_path)
    app = _app(db_path)
    resp, flash = _restore(
        app, 42, {"kind": "reply", "draft_id": str(gone)})
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert "done=draft_undo_gone" in location
    assert "focus_nonce" not in location
    assert flash is None


def test_restore_unknown_kind_clamps_to_reply(tmp_path):
    db_path, older, _newer, _gone = _seed_db(tmp_path)
    app = _app(db_path)
    resp, flash = _restore(
        app, 42, {"kind": "bogus", "draft_id": str(older)})
    assert resp.status_code == 302
    assert "done=draft_restored" in resp.headers["Location"]
    assert flash is not None


def test_restore_without_draft_id(tmp_path):
    db_path, _older, _newer, _gone = _seed_db(tmp_path)
    app = _app(db_path)
    resp, flash = _restore(app, 42, {"kind": "reply"})
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert "done=draft_restored" in location
    assert "focus_nonce" not in location
    assert flash is None


def test_cap_enforcement_discards_oldest_other(tmp_path):
    cap = support_routes.DRAFT_VERSION_CAP
    db_path = str(tmp_path / "support.db")
    now = timeutil.utc_now()
    with support_schema._connect(db_path) as conn:
        def add(body, age_days):
            cur = conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at, discarded_at)"
                " VALUES (7, 42, 'reply', ?, ?, NULL)",
                (body,
                 (now - timedelta(days=age_days)).isoformat()))
            return cur.lastrowid
        ids = [add("version %d" % i, cap - i)
               for i in range(cap)]
        target = ids[0]
        conn.commit()
    app = _app(db_path)
    # The form also carries unsaved current text, which the
    # restore parks as one more live version, pushing the
    # count past the cap.
    resp, flash = _restore(app, 42, {
        "kind": "reply", "draft_id": str(target),
        "current_body": "displaced current text"})
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert "done=draft_restored" in location
    assert "draft_evicted=1" in location
    assert flash is not None and flash["draft_id"] == target
    with support_schema._connect(db_path) as conn:
        rows = {
            r["id"]: r for r in conn.execute(
                "SELECT id, body, discarded_at"
                " FROM support_drafts").fetchall()}
    live_now = [r for r in rows.values()
                if r["discarded_at"] is None]
    assert len(live_now) == cap
    assert rows[target]["discarded_at"] is None
    # Exactly the oldest other version was discarded, and
    # the parked current text survived as a live version.
    assert rows[ids[1]]["discarded_at"] is not None
    for kept in ids[2:]:
        assert rows[kept]["discarded_at"] is None
    assert any(r["body"] == "displaced current text"
               for r in live_now)


def test_leaf_admin_back_patch_governs(tmp_path, monkeypatch):
    db_path, _o, _n, gone = _seed_db(tmp_path)
    app = _app(db_path)
    marker = object()
    monkeypatch.setattr(
        leaf, "_admin_back", lambda **kwargs: marker)
    with app.test_request_context(
            "/restore", method="POST",
            data={"kind": "reply", "draft_id": str(gone)}):
        session["user_id"] = 7
        assert leaf.admin_support_draft_restore(42) is marker


def test_resident_admin_back_patch_does_not_govern_leaf(
        tmp_path, monkeypatch):
    db_path, _o, _n, gone = _seed_db(tmp_path)
    app = _app(db_path)
    marker = object()
    monkeypatch.setattr(
        resident, "_admin_back", lambda **kwargs: marker)
    resp, _flash = _restore(
        app, 42, {"kind": "reply", "draft_id": str(gone)})
    assert resp is not marker
    assert resp.status_code == 302
    assert "done=draft_undo_gone" in resp.headers["Location"]


def test_leaf_connect_patch_governs(tmp_path, monkeypatch):
    db_path, older, _n, _g = _seed_db(tmp_path)
    app = _app(db_path)
    seen = []
    real_connect = leaf._connect

    def recording_connect(path):
        seen.append(path)
        return real_connect(path)

    monkeypatch.setattr(leaf, "_connect", recording_connect)
    resp, _flash = _restore(
        app, 42, {"kind": "reply", "draft_id": str(older)})
    assert resp.status_code == 302
    assert seen == [db_path]


def test_resident_connect_patch_does_not_govern_leaf(
        tmp_path, monkeypatch):
    db_path, _o, _n, gone = _seed_db(tmp_path)
    app = _app(db_path)

    def boom(path):
        raise AssertionError("resident _connect reached")

    monkeypatch.setattr(resident, "_connect", boom)
    resp, _flash = _restore(
        app, 42, {"kind": "reply", "draft_id": str(gone)})
    assert resp.status_code == 302
    assert "done=draft_undo_gone" in resp.headers["Location"]


def test_wrapper_delegates_through_leaf_module(
        tmp_path, monkeypatch):
    db_path, _o, _n, _g = _seed_db(tmp_path)
    app = _app(db_path)
    sentinel = object()
    monkeypatch.setattr(
        leaf, "admin_support_draft_restore",
        lambda message_id: sentinel)
    monkeypatch.setattr(
        support_route_guards.store, "get_user_by_id",
        lambda db_path, user_id: {"is_admin": 1})
    with app.test_request_context("/restore", method="POST"):
        session["user_id"] = 7
        assert resident.admin_support_draft_restore(42) is sentinel


def test_patching_wrapper_does_not_rebind_leaf(monkeypatch):
    before = leaf.admin_support_draft_restore
    monkeypatch.setattr(
        resident, "admin_support_draft_restore",
        lambda message_id: None)
    assert leaf.admin_support_draft_restore is before


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
