"""Track PO pins: the template partials group (_host,
_webhook_counts_view, _partials) lives in recurring_partials and is
re-exported identically by recurring.
"""

import os
import pickle
import subprocess
import sys
from datetime import timedelta

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import auth
import monitor
import recurring
import recurring_partials
import store
from timeutil import utc_now

MOVED = ("_host", "_webhook_counts_view", "_partials")


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(recurring, name) is getattr(recurring_partials, name)


def test_retained_namespace_on_recurring():
    # Names recurring no longer uses itself stay importable through
    # it, exactly as before the split (adversarial review, track PO).
    import flask
    import mailer
    from urllib.parse import urlsplit

    assert recurring.store is store
    assert recurring.mailer is mailer
    assert recurring.g is flask.g
    assert recurring.request is flask.request
    assert recurring.session is flask.session
    assert recurring.urlsplit is urlsplit


def test_leaf_collaborators_are_canonical_objects():
    import mailer
    import monitor as monitor_module
    import recurring_helpers
    import share_links

    assert recurring_partials.store is store
    assert recurring_partials.mailer is mailer
    assert recurring_partials.monitor is monitor_module
    assert recurring_partials._db is recurring_helpers._db
    assert recurring_partials._now is recurring_helpers._now
    assert recurring_partials.SHARE_EXPIRY_DAYS is share_links.SHARE_EXPIRY_DAYS


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys; sys.path.insert(0, '.');"
        "import recurring_partials;"
        "assert 'recurring' not in sys.modules, 'leaf pulled in recurring';"
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.dirname(os.path.abspath(__file__)) + "/..",
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(recurring_partials, name)
        assert fn.__module__ == "recurring_partials"
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickles_resolve_through_reexport():
    for name in MOVED:
        payload = b"crecurring\n" + name.encode() + b"\np0\n."
        assert pickle.loads(payload) is getattr(recurring_partials, name)


def test_host_round_trip():
    host = recurring_partials._host
    assert host("https://Example.com:8443/path?q=1") == "example.com"
    assert host("https://hooks.slack.com/services/x") == "hooks.slack.com"
    assert host("not a url") == "unknown host"
    assert host("") == "unknown host"
    assert recurring._host is host


def _seeded_app(tmp_path):
    db_path = str(tmp_path / "po.db")
    store.init_db(db_path)
    import app as app_module

    application = app_module.create_app(db_path)
    return application, db_path


def _seed_run(db_path):
    user_id = store.create_user(db_path, "po_user", auth.hash_password("pw123456"))
    contract = {"columns": [{"name": "id", "type": "integer", "required": True}]}
    dataset_id = store.create_dataset(db_path, user_id, "PO DS", contract)
    dataset = store.get_dataset(db_path, dataset_id)
    run_id = monitor.execute_run(db_path, dataset, "id\n1\n2\n", "f.csv")[0]
    return user_id, dataset_id, run_id


def test_partials_shape_and_share_view_round_trip(tmp_path):
    application, db_path = _seeded_app(tmp_path)
    with application.app_context():
        user_id, dataset_id, run_id = _seed_run(db_path)
        expires = (utc_now() + timedelta(days=7)).isoformat()
        store.create_share_link(db_path, run_id, "po-token-active", expires)
        past = (utc_now() - timedelta(days=1)).isoformat()
        store.create_share_link(db_path, run_id, "po-token-expired", past)
        views = recurring_partials._partials()
        assert sorted(views) == ["recurring_view", "share_view"]
        share = views["share_view"](run_id)
        statuses = sorted(link["status"] for link in share["links"])
        assert statuses == ["Active", "Expired"]
        assert share["expiry_days"] is recurring_partials.SHARE_EXPIRY_DAYS
        assert share["error"] is None


def test_share_view_empty_state_round_trip(tmp_path):
    application, db_path = _seeded_app(tmp_path)
    with application.app_context():
        user_id, dataset_id, run_id = _seed_run(db_path)
        share = recurring_partials._partials()["share_view"](run_id)
        assert share["links"] == []
        assert share["error"] is None


def test_recurring_view_round_trip(tmp_path):
    application, db_path = _seeded_app(tmp_path)
    with application.app_context():
        user_id, dataset_id, run_id = _seed_run(db_path)
    with application.test_request_context(f"/datasets/{dataset_id}"):
        from flask import session

        session["user_id"] = user_id
        view = recurring_partials._partials()["recurring_view"](dataset_id)
        assert view["source_host"] is None
        assert view["webhook_host"] is None
        assert view["mail_enabled"] is False
        assert view["email_alerts"] is False
        assert view["webhook_dropped"] == 0 or view["webhook_dropped"] == {}
        assert view["owner_timezone"] == ""
        assert view["webhook_test"] is None


def test_webhook_counts_view_round_trip(tmp_path):
    application, db_path = _seeded_app(tmp_path)
    with application.app_context():
        user_id, dataset_id, run_id = _seed_run(db_path)
        counts = recurring_partials._webhook_counts_view(dataset_id, None)
        assert counts["webhook_attempted_failed"] in (0, {})
        assert counts["webhook_pause_until"] is None
        assert counts["webhook_probe_until"] is None
        assert counts["owner_timezone"] == ""
        owner = store.get_user_by_id(db_path, user_id)
        counts = recurring_partials._webhook_counts_view(dataset_id, owner)
        assert counts["webhook_window_start"]


def test_leaf_globals_complete_and_shared():
    # Every global the moved bodies load (bytecode walk, nested
    # code objects included) resolves in the leaf, and every name
    # the leaf shares with recurring is the identical object.
    import builtins
    import dis

    def loaded_globals(fn):
        names = set()
        stack = [fn.__code__]
        while stack:
            code = stack.pop()
            for ins in dis.get_instructions(code):
                if ins.opname == "LOAD_GLOBAL":
                    names.add(ins.argval)
            for const in code.co_consts:
                if hasattr(const, "co_name"):
                    stack.append(const)
        return names

    for name in MOVED:
        fn = getattr(recurring_partials, name)
        for gname in loaded_globals(fn):
            assert gname in fn.__globals__ or hasattr(builtins, gname), (
                name,
                gname,
            )
            if gname in recurring.__dict__ and gname in fn.__globals__:
                assert fn.__globals__[gname] is recurring.__dict__[gname], (
                    name,
                    gname,
                )


def test_leaf_is_patch_target_not_recurring(tmp_path, monkeypatch):
    application, db_path = _seeded_app(tmp_path)
    with application.app_context():
        user_id, dataset_id, run_id = _seed_run(db_path)
    sentinel = {"po_sentinel": "leaf"}

    def fake_counts(dataset_id, owner):
        return dict(sentinel)

    monkeypatch.setattr(recurring_partials, "_webhook_counts_view", fake_counts)
    with application.test_request_context(f"/datasets/{dataset_id}"):
        from flask import session

        session["user_id"] = user_id
        view = recurring_partials._partials()["recurring_view"](dataset_id)
        assert view["po_sentinel"] == "leaf"
    monkeypatch.undo()
    # Rebinding the name on recurring leaves the leaf body untouched.
    monkeypatch.setattr(recurring, "_host", lambda url: "stubbed")
    assert recurring_partials._host("https://example.com/x") == "example.com"


def test_reverse_import_order_identity():
    code = (
        "import sys; sys.path.insert(0, '.');"
        "import recurring_partials; import recurring;"
        "assert recurring._partials is recurring_partials._partials;"
        "assert recurring._host is recurring_partials._host;"
        "assert recurring._webhook_counts_view"
        " is recurring_partials._webhook_counts_view;"
        "print('ordered')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.dirname(os.path.abspath(__file__)) + "/..",
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ordered" in result.stdout


def test_context_processor_registered_on_blueprint(tmp_path):
    application, db_path = _seeded_app(tmp_path)
    processors = application.template_context_processors[None]
    assert recurring_partials._partials in processors
