"""Dashboard, contract import/export, digest, alerts, and run
routes (track FE).

Extracted verbatim from app.py with no behavior change: same
URLs, methods, and endpoint names. Mechanical edits only: the
create_app closure db_path reads current_app.config["DB_PATH"],
app.config reads current_app.config, route decorators became
the explicit register tables below, and the create-token and
measurement helpers are the shared route_helpers functions the
closure aliases pointed at (track EZ).

The routes originally sat in two places in create_app (the
dashboard group before the auth routes, the digest/alerts/runs
group after the acknowledgement routes), so registration is
split the same way and rule order is preserved exactly.
app.py re-exports the contract import helpers.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint
endpoints and these bare endpoint names predate the extraction;
they are pinned by tests/test_dashboard_routes_fe.py.

Track HU moved the digest/alerts/runs group into run_routes.py;
this module re-exports it identically. Track IT moved the
dashboard home group into dashboard_home_routes.py; this
module re-exports it identically and keeps registration.
Track KS moved the contract import/export group into
contract_io_routes.py; this module re-exports it
identically and keeps registration.
"""

import auth
import contract_io_routes
import dashboard_home_routes
import route_helpers
import run_routes

login_required = auth.login_required
_issue_create_token = route_helpers.issue_create_token

# Contract import/export group lives in contract_io_routes
# (track KS); re-exported identically.
_CONTRACT_COLUMN_KEYS = contract_io_routes._CONTRACT_COLUMN_KEYS
_keep_contract_key = contract_io_routes._keep_contract_key
CONTRACT_EXPORT_FORMAT = contract_io_routes.CONTRACT_EXPORT_FORMAT
CONTRACT_IMPORT_MAX_BYTES = (
    contract_io_routes.CONTRACT_IMPORT_MAX_BYTES)
_sanitize_contract_name = contract_io_routes._sanitize_contract_name
_parse_contract_import = contract_io_routes._parse_contract_import
dataset_contract_export = contract_io_routes.dataset_contract_export
dataset_contract_import = contract_io_routes.dataset_contract_import


# Dashboard home group lives in dashboard_home_routes
# (track IT); re-exported identically.
_render_dashboard = dashboard_home_routes._render_dashboard
_beta_state_with_dismiss = (
    dashboard_home_routes._beta_state_with_dismiss)
beta_reminder_dismiss = dashboard_home_routes.beta_reminder_dismiss
dashboard = dashboard_home_routes.dashboard
dataset_sample = dashboard_home_routes.dataset_sample
dataset_sample_delete = dashboard_home_routes.dataset_sample_delete


def register_dashboard(app):
    """Dashboard group, registered where it originally sat."""
    app.add_url_rule(
        "/beta-reminder-dismiss", endpoint="beta_reminder_dismiss",
        view_func=login_required(beta_reminder_dismiss),
        methods=["POST"])
    app.add_url_rule("/", endpoint="dashboard", view_func=dashboard)
    app.add_url_rule(
        "/datasets/sample", endpoint="dataset_sample",
        view_func=login_required(dataset_sample), methods=["POST"])
    app.add_url_rule(
        "/datasets/<int:dataset_id>/sample-delete",
        endpoint="dataset_sample_delete",
        view_func=login_required(dataset_sample_delete),
        methods=["POST"])
    app.add_url_rule(
        "/datasets/<int:dataset_id>/contract.json",
        endpoint="dataset_contract_export",
        view_func=login_required(dataset_contract_export))
    app.add_url_rule(
        "/datasets/import-contract",
        endpoint="dataset_contract_import",
        view_func=login_required(dataset_contract_import),
        methods=["POST"])


# Digest/alerts/runs group lives in run_routes (track HU);
# re-exported identically so existing callers are unchanged.
weekly_digest = run_routes.weekly_digest
alerts = run_routes.alerts
alert_acknowledge = run_routes.alert_acknowledge
run_detail = run_routes.run_detail
run_export = run_routes.run_export
api_dataset_runs = run_routes.api_dataset_runs
register_runs = run_routes.register_runs
