"""Track GB pins: dataset detail views live in their own module.

The dataset detail page plus its tags, run, schedule, run-now,
alert-rules, and allowed-values POST views moved verbatim from
builder_routes.py into dataset_detail_routes.py.
builder_routes.register() still registers every route in the
original order with the same URLs, methods, and bare endpoint
names, and builder_routes re-exports the moved views
identically, so callers are unchanged and the route map stays
at 110 rules.
"""

import subprocess
import sys
from pathlib import Path

import builder_routes
import dataset_detail_routes
from app import create_app

MOVED_NAMES = [
    "dataset_detail", "dataset_tags_add", "dataset_tags_remove",
    "dataset_run", "dataset_schedule", "dataset_run_now",
    "dataset_alert_rules", "dataset_add_allowed_value",
]

DETAIL_ROUTES = {
    ("/datasets/<int:dataset_id>", ("GET",), "dataset_detail"),
    ("/datasets/<int:dataset_id>/tags", ("POST",),
     "dataset_tags_add"),
    ("/datasets/<int:dataset_id>/tags/remove", ("POST",),
     "dataset_tags_remove"),
    ("/datasets/<int:dataset_id>/run", ("POST",), "dataset_run"),
    ("/datasets/<int:dataset_id>/schedule", ("POST",),
     "dataset_schedule"),
    ("/datasets/<int:dataset_id>/run-now", ("POST",),
     "dataset_run_now"),
    ("/datasets/<int:dataset_id>/alert-rules", ("POST",),
     "dataset_alert_rules"),
    ("/datasets/<int:dataset_id>/allowed-values", ("POST",),
     "dataset_add_allowed_value"),
}


def test_moved_views_reexported_identically():
    for name in MOVED_NAMES:
        assert getattr(builder_routes, name) is getattr(
            dataset_detail_routes, name), name


def test_detail_routes_leaf_imports_without_builder():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import dataset_detail_routes; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_detail_routes_exact_and_total_110(tmp_path):
    app = create_app(db_path=str(tmp_path / "gb.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert DETAIL_ROUTES <= rules
    assert len(rules) == 110
    for _, _, endpoint in DETAIL_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__wrapped__.__module__ == (
            "dataset_run_routes"
            if endpoint in ("dataset_run", "dataset_run_now")
            else "dataset_detail_routes")


def test_detail_view_round_trip(tmp_path):
    app = create_app(db_path=str(tmp_path / "gb.db"))
    client = app.test_client()
    # Signed out, the detail page redirects to sign in; a
    # missing dataset never renders for anyone.
    response = client.get("/datasets/1")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
