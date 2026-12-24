"""Dataset builder new-dataset route (track KK).

Extracted verbatim from builder_routes.py: the
/datasets/new GET/POST view (example/template prefill,
contract form parse, create-token resolution, and
create-once handling). builder_routes re-exports
dataset_new identically and registers it in the
original position, so URL, methods, bare endpoint
name, and rule order are unchanged. Patch
builder_new_routes for the moved view; rebinding
builder_routes.dataset_new does not affect the
registered view. The GET branch moved to
builder_new_get in track OY; patch
builder_new_get._render_dataset_new for GET renders,
since the leaf holds its own import of the renderer.
"""

from flask import (
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import builder_new_get
import checker
import datasets  # noqa: F401  (re-exported; identity pinned, used by builder_new_get)
import engine
import store
from builder_forms import (
    _builder_list_prefill,
    _builder_prefill,
    _builder_rule_prefill,
    _parse_contract_form,
)
from builder_infer_routes import _render_dataset_new
from route_helpers import (
    resolve_create_token as _resolve_create_token,
    secret_ring_kwargs as _secret_ring_kwargs,
)

# Re-exported identically (track OY): the GET branch lives
# in builder_new_get; dataset_new delegates to it through
# the module object so leaf patching intercepts.
dataset_new_get = builder_new_get.dataset_new_get


def dataset_new():
    if request.method == "GET":
        return builder_new_get.dataset_new_get()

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
