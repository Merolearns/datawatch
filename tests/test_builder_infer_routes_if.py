"""Track IF pins: inference view lives in builder_infer_routes.

The dataset inference POST view plus the builder page
renderer and its draft/error-target helpers moved verbatim
out of builder_routes.py. These pins prove the re-exports
are the identical functions, the leaf imports without
builder_routes, the route map is unchanged (same URL,
method, bare endpoint, total 110, view from the leaf), and
the moved view round trips for a signed-in user while
refusing signed-out callers.
"""

import subprocess
import sys

import builder_infer_routes
import builder_routes
from app import create_app

MOVED = [
    "_template_draft",
    "_example_draft",
    "_builder_error_target",
    "_render_dataset_new",
    "dataset_infer",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(builder_routes, name) is getattr(
            builder_infer_routes, name), name


def test_leaf_imports_without_builder_routes():
    code = (
        "import sys; import builder_infer_routes; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules; "
        "print(builder_infer_routes.dataset_infer.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "builder_infer_routes"


def test_route_exact_total_and_view_module(tmp_path):
    app = create_app(db_path=str(tmp_path / "if.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/datasets/new/infer", ("POST",),
            "dataset_infer") in rules
    assert len(rules) == 110
    view = app.view_functions["dataset_infer"]
    assert view.__wrapped__.__module__ == "builder_infer_routes"
    endpoints = [rule.endpoint
                 for rule in app.url_map.iter_rules()]
    assert endpoints.index("dataset_infer") < endpoints.index(
        "dataset_new")


def test_infer_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(db_path=str(tmp_path / "if.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    response = client.post("/datasets/new/infer", data={})
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    client.post(
        "/register",
        data={"username": "if_user", "password": "password123"},
    )
    lines = ["order_id,amount"] + [
        f"{1000 + i},{100 + i}.25" for i in range(24)
    ]
    draft = client.post(
        "/datasets/new/infer",
        data={
            "inference_name": "Monthly orders",
            "inference_text": "\n".join(lines),
        },
    )
    assert draft.status_code == 200
    assert b'value="inferred"' in draft.data
    # The resident builder page still renders through the
    # imported renderer.
    assert client.get("/datasets/new").status_code == 200
