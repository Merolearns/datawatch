"""Track RB pins: error pages live in edge_errors, edge re-exports.

The renderer and the four framework error handlers moved verbatim
from edge.py into edge_errors.py. edge keeps the redirect, security
headers, context processor, and favicon, and wires the handlers in
through edge_errors.register_error_handlers. These pins lock the
identity chain, the leaf isolation, both pickle paths, the handler
module home, and the rendered pages themselves.
"""

import os

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import pickle
import subprocess
import sys
from pathlib import Path

import edge
import edge_errors

ROOT = Path(__file__).resolve().parent.parent


def _make_app(tmp_path):
    from app import create_app

    return create_app(str(tmp_path / "rb.db"))


def test_render_error_identity():
    assert edge.render_error is edge_errors.render_error


def test_register_error_handlers_identity():
    assert edge.register_error_handlers is edge_errors.register_error_handlers


def test_render_error_module_home():
    assert edge_errors.render_error.__module__ == "edge_errors"
    assert edge_errors.register_error_handlers.__module__ == "edge_errors"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import edge_errors; "
        "assert 'edge' not in sys.modules, sorted(sys.modules); "
        "print('isolated')"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=str(ROOT), env=env,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(edge_errors.render_error)
    assert pickle.loads(blob) is edge_errors.render_error


def test_old_path_pickle_resolves_through_reexport():
    # A pickle naming the pre-split path edge.render_error must land
    # on the same function object through the re-export.
    blob = b"cedge\nrender_error\n."
    assert pickle.loads(blob) is edge_errors.render_error


def test_render_error_round_trip(tmp_path):
    app = _make_app(tmp_path)
    with app.test_request_context("/anything"):
        body, status = edge_errors.render_error(
            400, "A title", "A message body.")
    assert status == 400
    assert "A title" in body
    assert "A message body." in body


def test_handlers_registered_with_leaf_module_home(tmp_path):
    app = _make_app(tmp_path)
    spec = app.error_handler_spec[None]
    for code in (400, 404, 413, 500):
        handlers = spec[code]
        assert handlers, code
        for func in handlers.values():
            assert func.__module__ == "edge_errors", (code, func)


def test_404_page_round_trip(tmp_path):
    app = _make_app(tmp_path)
    client = app.test_client()
    response = client.get("/no-such-page-rb")
    assert response.status_code == 404
    assert b"Page not found" in response.data


def test_csrf_400_page_round_trip(tmp_path):
    app = _make_app(tmp_path)
    client = app.test_client()
    response = client.post(
        "/login", data={"username": "nobody", "password": "nope"})
    assert response.status_code == 400
    assert b"That form has expired" in response.data


def test_413_page_round_trip(tmp_path):
    app = _make_app(tmp_path)
    client = app.test_client()
    big = b"x" * (6 * 1024 * 1024)
    response = client.post(
        "/login", data=big, content_type="application/octet-stream")
    assert response.status_code == 413
    assert b"That file is too large" in response.data
