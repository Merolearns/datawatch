"""Track NB pins: measurement route views in their own leaf.

The download beacon and the admin measurement report views
moved verbatim from measurement_hooks.py into
measurement_routes.py, registered through
register_measurement_routes. measurement_hooks re-exports
that registrar identically and calls it at the same point
inside _measurement_hooks, so endpoints, registration
order, and the route table are unchanged.
measurement_routes is canonical for patching the moved name.
"""

import io
import json
import pickle
import subprocess
import sys
import time
from unittest import mock

import pytest

import events
import measurement_hooks
import measurement_routes
import store
from app import create_app


def test_registrar_reexported_identically():
    assert measurement_hooks.register_measurement_routes is (
        measurement_routes.register_measurement_routes)
    assert pickle.loads(pickle.dumps(
        measurement_routes.register_measurement_routes)) is (
        measurement_routes.register_measurement_routes)


def test_leaf_imports_without_measurement_hooks_or_app():
    code = (
        "import measurement_routes, sys; "
        "assert 'measurement_hooks' not in sys.modules; "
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


def test_route_table_views_and_order_from_leaf(built_app):
    rules = list(built_app.url_map.iter_rules())
    assert len(rules) == 110
    by_path = {rule.rule: rule for rule in rules}
    download = by_path["/measurement/download"]
    report = by_path["/admin/measurement"]
    assert download.endpoint == "measurement_download"
    assert report.endpoint == "measurement_report"
    assert "POST" in download.methods
    for rule in (download, report):
        view = built_app.view_functions[rule.endpoint]
        assert view.__module__ == "measurement_routes", rule.rule
    paths = [rule.rule for rule in rules]
    assert paths.index("/measurement/download") < paths.index(
        "/admin/measurement")


def test_download_and_report_round_trip(tmp_path):
    db = str(tmp_path / "flow.db")
    store.init_db(db)
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    # No recent checker run in the session: the beacon refuses.
    assert client.post("/measurement/download", json={
        "kind": "clean", "template_slug": "inferred",
    }).status_code == 400
    # The admin report hides from signed-out visitors.
    assert client.get("/admin/measurement").status_code == 404
    resp = client.post("/check", data={
        "template": "infer",
        "file": (io.BytesIO(b"a,b\n1,2\n"), "orders.csv"),
    })
    assert resp.status_code == 200
    assert client.post("/measurement/download", json={
        "kind": "clean", "template_slug": "inferred",
    }).status_code == 204
    with events.connect(db) as conn:
        rows = conn.execute(
            "SELECT event_type, properties_json FROM measurement_events "
            "WHERE event_type = 'checker_download'").fetchall()
    assert len(rows) == 1
    # Bucketed values only: kind and template slug, nothing else.
    assert json.loads(rows[0][1]) == {
        "kind": "clean", "template_slug": "inferred"}
    client.post("/register", data={
        "username": "nb-user", "password": "password123",
        "accept_beta": "1", "accept_limits": "1"})
    uid = store.get_user(db, "nb-user")["id"]
    events.main(["set-admin", "--db", db, "--user-id", str(uid)])
    assert client.get("/admin/measurement").status_code == 200
    assert client.get(
        "/admin/measurement?week=not-a-week").status_code == 400



def test_download_and_report_negative_pins(tmp_path):
    db = str(tmp_path / "neg.db")
    store.init_db(db)
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["measurement_run_at"] = time.time()
        sess["measurement_last_slug"] = "inferred"
    body = {"kind": "clean", "template_slug": "inferred"}
    # A cross-origin beacon call is refused even with a valid
    # recent run in the session.
    assert client.post("/measurement/download", json=body, headers={
        "Origin": "https://other.example"}).status_code == 400
    assert client.post(
        "/measurement/download", json=body).status_code == 204
    # The 61st download inside the hour is rate limited.
    with client.session_transaction() as sess:
        sess["measurement_download_times"] = [time.time()] * 60
    assert client.post(
        "/measurement/download", json=body).status_code == 429
    # A signed-in non-admin still gets the hidden 404.
    client.post("/register", data={
        "username": "nb-plain", "password": "password123",
        "accept_beta": "1", "accept_limits": "1"})
    assert client.get("/admin/measurement").status_code == 404
    uid = store.get_user(db, "nb-plain")["id"]
    events.main(["set-admin", "--db", db, "--user-id", str(uid)])
    # Report markup is escaped and the page is no-store.
    with mock.patch.object(
            events, "report", return_value="a<b>bold</b>"):
        page = client.get("/admin/measurement")
    assert page.status_code == 200
    assert page.headers["Cache-Control"] == "no-store"
    assert b"a&lt;b&gt;bold&lt;/b&gt;" in page.data
    assert b"a<b>bold</b>" not in page.data
