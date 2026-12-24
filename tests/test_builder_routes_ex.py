"""Track EX pins: builder/detail routes live in builder_routes.

Before the extraction the builder form helpers and the
infer/new/detail/tags/run/schedule/alert-rules/allowed-values
routes sat inside app.py. These pins prove the move to
builder_routes.py preserved the route map exactly: same URLs,
methods, and bare endpoint names, same total rule count as the
pre-extraction baseline (110), views really from
builder_routes, and the builder form helpers re-exported by
app are the identical objects.
"""

import app as app_module
import builder_routes
from app import create_app

BUILDER_ROUTES = {
    ("/datasets/new/infer", ("POST",), "dataset_infer"),
    ("/datasets/new", ("GET", "POST"), "dataset_new"),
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


def _rules(app):
    return {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }


def test_builder_routes_exact(tmp_path):
    app = create_app(db_path=str(tmp_path / "ex.db"))
    assert BUILDER_ROUTES <= _rules(app)


def test_no_prefixed_endpoints_and_total_110(tmp_path):
    app = create_app(db_path=str(tmp_path / "ex.db"))
    rules = _rules(app)
    assert len(rules) == 110
    assert not any(
        endpoint.startswith("builder_routes.")
        for _, _, endpoint in rules)


def test_views_live_in_builder_routes(tmp_path):
    app = create_app(db_path=str(tmp_path / "ex.db"))
    for _, _, endpoint in BUILDER_ROUTES:
        view = app.view_functions[endpoint]
        # login_required wraps the view; the wrapped function
        # is the original. The detail group moved to
        # dataset_detail_routes in track GB, infer to
        # builder_infer_routes in track IF, and new to
        # builder_new_routes in track KK, and the
        # run-execution views to dataset_run_routes
        # in track OH.
        expected = (
            "builder_infer_routes"
            if endpoint == "dataset_infer"
            else "builder_new_routes"
            if endpoint == "dataset_new"
            else "dataset_run_routes"
            if endpoint in ("dataset_run", "dataset_run_now")
            else "dataset_detail_routes")
        assert view.__wrapped__.__module__ == expected


def test_helper_reexport_identity():
    for name in (
            "_col", "ORDERS_CONTRACT", "_to_limit",
            "_parse_contract_form", "_parse_expected_lists_form",
            "_list_rows", "_builder_list_prefill",
            "_parse_cross_rules_form", "_rule_rows",
            "_builder_rule_prefill", "_keep_contract_key",
            "_builder_prefill", "_CONTRACT_COLUMN_KEYS",
            "CONTRACT_EXPORT_FORMAT", "CONTRACT_IMPORT_MAX_BYTES"):
        assert getattr(app_module, name) is getattr(
            builder_routes, name), name


def test_builder_rule_order_preserved(tmp_path):
    # Unsorted registration order: the builder group sits
    # between logout and the acknowledgement group, in the
    # original sequence (adversarial review, track EX).
    app = create_app(db_path=str(tmp_path / "ex.db"))
    endpoints = [rule.endpoint
                 for rule in app.url_map.iter_rules()]
    builder = [endpoint for endpoint in endpoints
               if endpoint in {route[2] for route in BUILDER_ROUTES}]
    assert builder == [
        "dataset_infer", "dataset_new", "dataset_detail",
        "dataset_tags_add", "dataset_tags_remove", "dataset_run",
        "dataset_schedule", "dataset_run_now",
        "dataset_alert_rules", "dataset_add_allowed_value",
    ]
    assert endpoints.index("logout") < endpoints.index(
        "dataset_infer")
    assert endpoints.index(
        "dataset_add_allowed_value") < endpoints.index(
            "dataset_accept_group_rename")


def test_builder_routes_reject_logged_out(tmp_path):
    # Every moved route keeps its login gate after the move
    # from decorator to registration table.
    app = create_app(db_path=str(tmp_path / "ex.db"))
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    paths = [
        ("POST", "/datasets/new/infer"),
        ("GET", "/datasets/new"),
        ("POST", "/datasets/new"),
        ("GET", "/datasets/1"),
        ("POST", "/datasets/1/tags"),
        ("POST", "/datasets/1/tags/remove"),
        ("POST", "/datasets/1/run"),
        ("POST", "/datasets/1/schedule"),
        ("POST", "/datasets/1/run-now"),
        ("POST", "/datasets/1/alert-rules"),
        ("POST", "/datasets/1/allowed-values"),
    ]
    for method, path in paths:
        response = client.open(path, method=method)
        assert response.status_code == 302, (method, path)
        assert "/login" in response.headers["Location"]
