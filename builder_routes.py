"""Dataset builder and detail routes (track EX).

Extracted verbatim from app.py (the
new/detail/tags/run/schedule/alert-rules/allowed-values
route group; the builder form helpers moved on to
builder_forms.py in track FA, the detail group to
dataset_detail_routes.py in track GB, and the inference
view plus builder page renderer to builder_infer_routes.py
in track IF, and the new-dataset view to
builder_new_routes.py in track KK, all re-exported below) with no
behavior change: same URLs, methods, and endpoint names.
Mechanical edits only: the create_app closure db_path reads
current_app.config["DB_PATH"], route decorators became the
explicit register() table below, and the create-token helpers
are local copies reading config through current_app (the
originals stay in app.py for the contract import route, the
same pattern as ack_routes in track EW). app.py re-exports the
builder form helpers for the trust route registration.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint
endpoints and these bare endpoint names predate the extraction;
they are pinned by tests/test_builder_routes_ex.py.
"""


import ack_routes
import builder_forms
import builder_infer_routes
import builder_new_routes
import dataset_detail_routes
import route_helpers
from auth import login_required

_render_dataset = ack_routes.render_dataset
_measurement_emit = route_helpers.measurement_emit
_token_epoch = route_helpers.token_epoch
_secret_ring_kwargs = route_helpers.secret_ring_kwargs
_issue_create_token = route_helpers.issue_create_token
_valid_create_token = route_helpers.valid_create_token
_stale_legit_create_token = route_helpers.stale_legit_create_token
_resolve_create_token = route_helpers.resolve_create_token





# Builder form helpers live in builder_forms.py (track FA);
# re-exported identically so callers are unchanged.
_col = builder_forms._col
ORDERS_CONTRACT = builder_forms.ORDERS_CONTRACT
_to_limit = builder_forms._to_limit
_parse_contract_form = builder_forms._parse_contract_form
_parse_expected_lists_form = (
    builder_forms._parse_expected_lists_form)
_list_rows = builder_forms._list_rows
_builder_list_prefill = builder_forms._builder_list_prefill
_parse_cross_rules_form = builder_forms._parse_cross_rules_form
_rule_rows = builder_forms._rule_rows
_builder_rule_prefill = builder_forms._builder_rule_prefill
CONTRACT_EXPORT_FORMAT = builder_forms.CONTRACT_EXPORT_FORMAT
CONTRACT_IMPORT_MAX_BYTES = (
    builder_forms.CONTRACT_IMPORT_MAX_BYTES)
_CONTRACT_COLUMN_KEYS = builder_forms._CONTRACT_COLUMN_KEYS
_keep_contract_key = builder_forms._keep_contract_key
_builder_prefill = builder_forms._builder_prefill

# Inference view and builder page renderer live in
# builder_infer_routes.py (track IF); re-exported
# identically so callers are unchanged. dataset_new
# below renders through the imported renderer.
_template_draft = builder_infer_routes._template_draft
_example_draft = builder_infer_routes._example_draft
_builder_error_target = (
    builder_infer_routes._builder_error_target)
_render_dataset_new = (
    builder_infer_routes._render_dataset_new)
dataset_infer = builder_infer_routes.dataset_infer


dataset_new = builder_new_routes.dataset_new

# Dataset detail/action views live in dataset_detail_routes.py
# (track GB); re-exported identically so callers are unchanged.
dataset_detail = dataset_detail_routes.dataset_detail
dataset_tags_add = dataset_detail_routes.dataset_tags_add
dataset_tags_remove = dataset_detail_routes.dataset_tags_remove
dataset_run = dataset_detail_routes.dataset_run
dataset_schedule = dataset_detail_routes.dataset_schedule
dataset_run_now = dataset_detail_routes.dataset_run_now
dataset_alert_rules = dataset_detail_routes.dataset_alert_rules
dataset_add_allowed_value = (
    dataset_detail_routes.dataset_add_allowed_value)



def register(app):
    # Registered where these routes originally sat in create_app,
    # so rule order is preserved exactly.
    app.add_url_rule("/datasets/new/infer", endpoint="dataset_infer",
                     view_func=login_required(dataset_infer),
                     methods=["POST"])
    app.add_url_rule("/datasets/new", endpoint="dataset_new",
                     view_func=login_required(dataset_new),
                     methods=["GET", "POST"])
    app.add_url_rule("/datasets/<int:dataset_id>",
                     endpoint="dataset_detail",
                     view_func=login_required(dataset_detail),
                     methods=["GET"])
    app.add_url_rule("/datasets/<int:dataset_id>/tags",
                     endpoint="dataset_tags_add",
                     view_func=login_required(dataset_tags_add),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/tags/remove",
                     endpoint="dataset_tags_remove",
                     view_func=login_required(dataset_tags_remove),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/run",
                     endpoint="dataset_run",
                     view_func=login_required(dataset_run),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/schedule",
                     endpoint="dataset_schedule",
                     view_func=login_required(dataset_schedule),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/run-now",
                     endpoint="dataset_run_now",
                     view_func=login_required(dataset_run_now),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/alert-rules",
                     endpoint="dataset_alert_rules",
                     view_func=login_required(dataset_alert_rules),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/allowed-values",
                     endpoint="dataset_add_allowed_value",
                     view_func=login_required(
                         dataset_add_allowed_value),
                     methods=["POST"])
