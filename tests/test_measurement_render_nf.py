"""Track NF pins: the template-rendered measurement receiver
in its own leaf.

The receiver that watches rendered checker results moved
from measurement_hooks.py into measurement_render.py behind
the make_render_receiver factory. measurement_hooks builds
it through the leaf and connects it to the template_rendered
signal exactly as before, so the recorded events are
unchanged. measurement_render is canonical for patching the
moved name.
"""

import io
import json
import pickle
import subprocess
import sys

import pytest

import events
import measurement_hooks
import measurement_render
import store
from app import create_app


def test_factory_bound_through_leaf():
    assert measurement_hooks.measurement_render is measurement_render
    assert pickle.loads(pickle.dumps(
        measurement_render.make_render_receiver)) is (
        measurement_render.make_render_receiver)


def test_leaf_imports_without_measurement_hooks():
    code = (
        "import measurement_render, sys; "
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


def test_receiver_comes_from_leaf(built_app):
    receiver = built_app.extensions["measurement_render_receiver"]
    assert receiver.__module__ == "measurement_render"
    fresh = measurement_render.make_render_receiver(built_app)
    assert fresh.__module__ == "measurement_render"
    assert fresh is not receiver


def test_receiver_ignores_non_checker_requests(built_app):
    receiver = built_app.extensions["measurement_render_receiver"]
    template = type("T", (), {"name": "check_result.html"})()
    with built_app.test_request_context("/", method="GET"):
        assert receiver(None, template, {}) is None


def _saved(db, typ):
    with events.connect(db) as conn:
        rows = conn.execute(
            "SELECT * FROM measurement_events ORDER BY id").fetchall()
    return [
        dict(r, properties=json.loads(r["properties_json"]))
        for r in rows if r["event_type"] == typ
    ]


def test_receiver_round_trip(tmp_path):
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
    completed = _saved(db, "checker_run_completed")
    assert completed
    assert completed[-1]["properties"]["template_slug"] == "inferred"
    assert completed[-1]["properties"]["file_type"] == "csv"
    resp = client.post("/check", data={})
    assert resp.status_code in (400, 413, 429)
    failed = _saved(db, "checker_run_failed")
    assert failed
    assert failed[-1]["properties"]["failure_class"] == "missing_file"
