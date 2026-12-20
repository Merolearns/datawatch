"""Track MR pins: measurement hooks in their own leaf.

_measurement_hooks moved verbatim from app.py into
measurement_hooks.py. app re-exports it identically, so
create_app wiring, the route table, and startup behavior are
unchanged. measurement_hooks is canonical for patching the
moved name.
"""

import io
import pickle
import subprocess
import sys

import pytest

import app as app_module
import events
import measurement_hooks
import store
from app import create_app


def test_moved_name_reexported_identically():
    assert app_module._measurement_hooks is (
        measurement_hooks._measurement_hooks)
    assert pickle.loads(pickle.dumps(
        app_module._measurement_hooks)) is (
        measurement_hooks._measurement_hooks)


def test_leaf_imports_without_app():
    code = (
        "import measurement_hooks, sys; "
        "assert 'app' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def built_app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


def test_route_table_and_views_from_leaf(built_app):
    rules = list(built_app.url_map.iter_rules())
    assert len(rules) == 110
    by_path = {rule.rule: rule for rule in rules}
    assert "/measurement/download" in by_path
    assert "/admin/measurement" in by_path
    for path in ("/measurement/download", "/admin/measurement"):
        view = built_app.view_functions[by_path[path].endpoint]
        assert view.__module__ == "measurement_routes", path


def test_factory_round_trip(built_app):
    client = built_app.test_client()
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}
    landing = client.get("/")
    assert landing.status_code == 200
    # The measurement download guard still refuses a call with
    # no recent checker run in the session, and the admin
    # report still hides from signed-out visitors.
    assert client.post("/measurement/download", json={
        "kind": "clean", "template_slug": "x"}).status_code == 400
    assert client.get("/admin/measurement").status_code == 404


def test_measurement_flow_end_to_end(tmp_path):
    # Positive paths for all four extracted pieces: the
    # template-rendered receiver, the after-request emitter,
    # and both routes succeeding.
    db = str(tmp_path / "flow.db")
    store.init_db(db)
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    resp = client.post("/check", data={
        "template": "infer",
        "file": (io.BytesIO(b"a,b\n1,2\n"), "orders.csv"),
    })
    assert resp.status_code == 200
    with events.connect(db) as conn:
        types = [r[0] for r in conn.execute(
            "SELECT event_type FROM measurement_events").fetchall()]
    assert "checker_run_completed" in types
    assert client.post("/measurement/download", json={
        "kind": "clean", "template_slug": "inferred",
    }).status_code == 204
    client.post("/register", data={
        "username": "flow-user", "password": "password123",
        "accept_beta": "1", "accept_limits": "1"})
    uid = store.get_user(db, "flow-user")["id"]
    events.main(["set-admin", "--db", db, "--user-id", str(uid)])
    assert client.get("/admin/measurement").status_code == 200
