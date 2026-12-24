"""Track NR pins: the after-request measurement handler lives in
measurement_response.py behind make_response_handler, registered by
measurement_hooks at the same point as before. Behavior is unchanged:
page views, completed runs, and the download beacon script injection
all flow through the moved handler, and only bucketed values are
recorded (no file names, cell values, or emails).
"""

import io
import json
import logging
import pickle
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import app as app_module
import measurement_hooks
import measurement_response

REPO_ROOT = Path(__file__).resolve().parent.parent


def _events(db_path, event_type):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT properties_json FROM measurement_events"
            " WHERE event_type = ? ORDER BY id",
            (event_type,),
        ).fetchall()
    finally:
        conn.close()
    return [json.loads(r[0]) for r in rows]


def test_factory_identity_and_leaf_module():
    assert measurement_hooks.measurement_response is measurement_response
    assert (
        measurement_response.make_response_handler.__module__
        == "measurement_response"
    )
    stub_app = SimpleNamespace(config={}, logger=logging.getLogger("nr"))
    handler = measurement_response.make_response_handler(
        stub_app, lambda *a: None, lambda: None
    )
    assert handler.__module__ == "measurement_response"
    assert (
        handler.__qualname__
        == "make_response_handler.<locals>.measurement_response"
    )


def test_factory_pickle_by_leaf_path():
    blob = pickle.dumps(measurement_response.make_response_handler)
    assert pickle.loads(blob) is measurement_response.make_response_handler


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import measurement_response\n"
        "assert 'measurement_hooks' not in sys.modules, 'hooks leaked'\n"
        "assert 'app' not in sys.modules, 'app leaked'\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_handler_registered_from_leaf(tmp_path):
    flask_app = app_module.create_app(str(tmp_path / "t.db"))
    handlers = flask_app.after_request_funcs[None]
    leaf_handlers = [
        h for h in handlers if h.__module__ == "measurement_response"
    ]
    assert len(leaf_handlers) == 1
    assert len(flask_app.url_map._rules) == 110


def test_template_page_view_round_trip(tmp_path):
    db_path = str(tmp_path / "t.db")
    client = app_module.create_app(db_path).test_client()
    resp = client.get("/check/klaviyo-list")
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("measurement_signup_source") == "template_page"
        assert sess.get("measurement_template_slug") == "klaviyo-list"
    views = _events(db_path, "checker_page_view")
    assert len(views) == 1
    props = views[0]
    assert set(props) == {
        "page",
        "template_slug",
        "referrer_class",
        "utm_source",
    }
    assert props["page"] == "template"
    assert props["template_slug"] == "klaviyo-list"
    assert props["referrer_class"] == "direct"


def test_checker_run_completed_round_trip(tmp_path):
    db_path = str(tmp_path / "t.db")
    client = app_module.create_app(db_path).test_client()
    page = client.get("/check/klaviyo-list")
    match = re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', page.data)
    assert match, "csrf token not found on template page"
    resp = client.post(
        "/check",
        data={
            "csrf_token": match.group(1).decode(),
            "file": (io.BytesIO(b"a,b\n1,2\n"), "data.csv"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert b"/measurement/download" in resp.data
    with client.session_transaction() as sess:
        assert sess.get("measurement_last_slug") == "inferred"
    runs = _events(db_path, "checker_run_completed")
    assert len(runs) == 1
    props = runs[0]
    assert props["template_slug"] == "inferred"
    assert props["file_type"] == "csv"
    assert set(props) <= {
        "file_type",
        "row_bucket",
        "score_bucket",
        "template_slug",
        "violation_bucket",
    }
