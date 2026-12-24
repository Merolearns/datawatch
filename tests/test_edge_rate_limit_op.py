"""Track OP pins: the per-address edge request cap lives in
edge_rate_limit.py; edge re-exports both names identically.

The limiter is a security control (request cap), so the pins cover
the config parse, the 429 round trip with Retry-After, the exempt
paths, the disabled state, and the registration order inside
register_edge (the cap hook runs before the HTTPS redirect hook).
"""

import pickle
import subprocess
import sys

from flask import Flask

import edge
import edge_rate_limit


def _stub_render_error(status, title, message, link=None,
                       focus_heading=False):
    return (f"{status} {title}: {message}", status)


def _mini_app(limit):
    app = Flask(__name__)
    app.config["EDGE_RATE_LIMIT_PER_MINUTE"] = limit
    app.before_request(
        edge_rate_limit.make_rate_limit_hook(app, _stub_render_error))

    @app.route("/")
    def _index():
        return "ok"

    @app.route("/healthz")
    def _healthz():
        return "ok"

    return app


def test_reexport_identity():
    assert edge._edge_rate_limit is edge_rate_limit._edge_rate_limit
    assert edge.make_rate_limit_hook is edge_rate_limit.make_rate_limit_hook


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import edge_rate_limit\n"
        "assert 'edge' not in sys.modules, sorted(sys.modules)\n"
        "assert 'app' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        cwd=str(__file__).rsplit("/", 2)[0])
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_hook_name_preserved():
    app = Flask(__name__)
    hook = edge_rate_limit.make_rate_limit_hook(app, _stub_render_error)
    assert hook.__name__ == "_rate_limit"


def test_config_default(monkeypatch):
    monkeypatch.delenv("DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE",
                       raising=False)
    app = Flask(__name__)
    assert edge_rate_limit._edge_rate_limit(app) == 1800


def test_config_env_override(monkeypatch):
    monkeypatch.setenv("DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE", "42")
    app = Flask(__name__)
    assert edge_rate_limit._edge_rate_limit(app) == 42


def test_config_app_config_wins_and_clamps(monkeypatch):
    monkeypatch.setenv("DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE", "42")
    app = Flask(__name__)
    app.config["EDGE_RATE_LIMIT_PER_MINUTE"] = 7
    assert edge_rate_limit._edge_rate_limit(app) == 7
    app.config["EDGE_RATE_LIMIT_PER_MINUTE"] = -5
    assert edge_rate_limit._edge_rate_limit(app) == 0
    app.config["EDGE_RATE_LIMIT_PER_MINUTE"] = "not-a-number"
    assert edge_rate_limit._edge_rate_limit(app) == 1800


def test_hook_round_trip_429():
    app = _mini_app(2)
    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/").status_code == 200
    resp = client.get("/")
    assert resp.status_code == 429
    assert "Too many requests" in resp.get_data(as_text=True)
    retry = int(resp.headers["Retry-After"])
    assert 1 <= retry <= 61


def test_hook_exempt_paths_and_disabled():
    app = _mini_app(1)
    client = app.test_client()
    assert client.get("/").status_code == 200
    # /healthz never counts against the cap.
    for _ in range(3):
        assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 429
    off = _mini_app(0)
    off_client = off.test_client()
    for _ in range(5):
        assert off_client.get("/").status_code == 200


def test_hook_state_is_per_app():
    first = _mini_app(1)
    second = _mini_app(1)
    assert first.test_client().get("/").status_code == 200
    assert first.test_client().get("/").status_code == 429
    assert second.test_client().get("/").status_code == 200


def test_pickle_paths():
    payload = pickle.dumps(edge_rate_limit._edge_rate_limit)
    assert b"edge_rate_limit" in payload
    assert pickle.loads(payload) is edge_rate_limit._edge_rate_limit
    old = b"cedge\n_edge_rate_limit\n."
    assert pickle.loads(old) is edge_rate_limit._edge_rate_limit


def test_register_edge_hook_order(tmp_path):
    import app as app_module
    app = app_module.create_app(str(tmp_path / "op.db"))
    names = [fn.__name__ for fn in app.before_request_funcs[None]]
    assert "_rate_limit" in names
    assert "_https_redirect" in names
    assert names.index("_rate_limit") < names.index("_https_redirect")
