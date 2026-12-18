"""Dataset builder and detail routes (track EX).

Extracted verbatim from app.py (the
new/detail/tags/run/schedule/alert-rules/allowed-values
route group; the builder form helpers moved on to
builder_forms.py in track FA, the detail group to
dataset_detail_routes.py in track GB, and the inference
view plus builder page renderer to builder_infer_routes.py
in track IF, all re-exported below) with no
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

from flask import (
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import ack_routes
import builder_forms
import builder_infer_routes
import checker
import dataset_detail_routes
import engine
import route_helpers
import datasets
import store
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


def dataset_new():
    if request.method == "GET":
        example_slug = request.args.get("example", "")
        if example_slug:
            contract = checker.example_contract(example_slug)
            if contract is None:
                return _render_dataset_new(
                    error="That example does not exist. Pick one from the list.",
                    status=400,
                )
            if (
                len(store.list_datasets(current_app.config["DB_PATH"], session["user_id"]))
                >= datasets.MAX_DATASETS_PER_ACCOUNT
            ):
                return _render_dataset_new(
                    error=(
                        "Dataset limit reached "
                        f"({datasets.MAX_DATASETS_PER_ACCOUNT} per account during "
                        "beta). Delete a dataset you no longer need, then try "
                        "again."
                    ),
                    status=400,
                )
            return _render_dataset_new(
                prefill=contract["columns"],
                prefill_rules=contract.get("cross_rules"),
                dataset_name=contract["name"],
                contract_origin="example",
                example_slug=example_slug,
            )
        slug = request.args.get("template", "")
        if not slug:
            return _render_dataset_new()
        variant = request.args.get("variant", "full")
        if variant not in checker.TEMPLATE_VARIANTS:
            return _render_dataset_new(
                error="Pick the full template or required columns only.",
                status=400,
            )
        contract = checker.template_contract(slug, variant)
        if contract is None:
            if slug in checker.TEMPLATES:
                # Required-only asked for a template whose vendor
                # requires no single column (Klaviyo).
                return _render_dataset_new(
                    error=(
                        "That template has no required-only contract: "
                        "the vendor requires no single column. Use the "
                        "full template and remove columns you do not "
                        "receive."
                    ),
                    status=400,
                )
            return _render_dataset_new(
                error="That template does not exist. Pick one from the list.",
                status=400,
            )
        if (
            len(store.list_datasets(current_app.config["DB_PATH"], session["user_id"]))
            >= datasets.MAX_DATASETS_PER_ACCOUNT
        ):
            return _render_dataset_new(
                error=(
                    "Dataset limit reached "
                    f"({datasets.MAX_DATASETS_PER_ACCOUNT} per account during "
                    "beta). Delete a dataset you no longer need, then try "
                    "again."
                ),
                status=400,
            )
        return _render_dataset_new(
            prefill=contract["columns"],
            dataset_name=contract["name"],
            contract_origin="template",
            template_slug=slug,
            template_variant=variant,
        )

    template_slug = request.form.get("template_slug", "")
    template_variant = request.form.get("template_variant", "full")
    example_slug = request.form.get("example_slug", "")
    if template_variant not in checker.TEMPLATE_VARIANTS:
        template_variant = "full"
    if (
        request.form.get("contract_origin") == "template"
        and template_slug in checker.TEMPLATES
    ):
        contract_origin = "template"
        example_slug = ""
    elif (
        request.form.get("contract_origin") == "example"
        and example_slug in checker.EXAMPLES
    ):
        contract_origin = "example"
        template_slug = ""
        template_variant = "full"
    elif request.form.get("contract_origin") == "inferred":
        contract_origin = "inferred"
        template_slug = ""
        template_variant = "full"
        example_slug = ""
    else:
        contract_origin = "manual"
        template_slug = ""
        template_variant = "full"
        example_slug = ""
    contract, error = _parse_contract_form(request.form)
    dataset_name = (
        request.form.get("dataset_name", "").strip()[:engine.MAX_NAME]
        or "orders"
    )
    if error:
        return _render_dataset_new(
            error=error,
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            create_token=request.form.get("create_token") or None,
        )

    if not contract["columns"]:
        return _render_dataset_new(
            error="A dataset needs at least one column.",
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            create_token=request.form.get("create_token") or None,
        )

    token, refused, unverified = _resolve_create_token(
        request.form.get("create_token", ""))
    if refused:
        return _render_dataset_new(
            error=(
                "This account has submitted too many "
                "forms that could not be verified, so "
                "this dataset was not created. Your "
                "entries are kept below. Wait 15 "
                "minutes, then submit this form again."
            ),
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            status=429,
        )
    try:
        dataset_id, create_state = store.create_dataset_once(
            current_app.config["DB_PATH"], session["user_id"], contract["name"],
            contract, token,
            secret=current_app.config["SECRET_KEY"],
            **_secret_ring_kwargs(),
        )
    except store.QuotaExceeded as exc:
        return _render_dataset_new(
            error=str(exc),
            prefill=contract["columns"],
            prefill_rules=contract.get("cross_rules"),
            prefill_lists=contract.get("expected_lists"),
            dataset_name=contract["name"],
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            create_token=request.form.get("create_token") or None,
            status=400,
        )
    if create_state in ("mismatch", "gone", "expired"):
        # Edited retry or deleted original: nothing was
        # created or changed. Show the edited values back
        # with a fresh token so creating a separate
        # dataset is an explicit submit, never automatic.
        if create_state == "mismatch":
            original = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
            error = (
                "This form was already submitted and "
                f"created \u201c{original['name']}\u201d. "
                "The changes in this retry were not saved. "
                "Open that dataset from your dashboard, or "
                "submit this form again to create a "
                "separate dataset with the values below."
            )
        elif create_state == "expired":
            error = (
                "This form was already submitted more "
                "than seven days ago, so it cannot be "
                "reused. Nothing was created. Check your "
                "dashboard for the dataset it created, or "
                "submit this form again to create a "
                "separate dataset with the values below."
            )
        else:
            error = (
                "This form created a dataset earlier, but "
                "that dataset has since been deleted, so "
                "nothing was restored. Submit this form "
                "again to create a new dataset with the "
                "values below, or leave this page to "
                "cancel."
            )
        error_link = None
        if create_state == "mismatch":
            original = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
            if original is not None:
                error_link = (
                    url_for("dataset_detail",
                            dataset_id=dataset_id),
                    f"Open \u201c{original['name']}\u201d",
                )
        return _render_dataset_new(
            error=error,
            error_link=error_link,
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            status=409,
        )
    session["builder_saved_draft"] = (
        "datawatch-builder-draft:"
        + session["username"] + ":/datasets/new")
    if create_state == "replay":
        return redirect(url_for(
            "dataset_detail", dataset_id=dataset_id,
            notice="already-created"))
    if unverified:
        return redirect(url_for(
            "dataset_detail", dataset_id=dataset_id,
            notice="unverified-form"))
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id))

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
