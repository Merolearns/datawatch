"""Dataset builder new-dataset GET handling (track OY).

Extracted verbatim from builder_new_routes.py: the
/datasets/new GET branch (example and template prefill,
including the per-account dataset limit check).
builder_new_routes.dataset_new stays the registered
view and delegates GET requests here through the
builder_new_get module object, so patching
builder_new_get.dataset_new_get intercepts the GET
branch; builder_new_routes also re-exports
dataset_new_get identically. URL, methods, bare
endpoint name, rule order, and the total route count
are unchanged. Patch seam: this leaf holds its own
import of _render_dataset_new from builder_infer_routes,
so patch builder_new_get._render_dataset_new (or
builder_infer_routes._render_dataset_new) for GET
renders; patching builder_new_routes._render_dataset_new
affects only the resident POST branch.
"""

from flask import current_app, request, session

import checker
import datasets
import store
from builder_infer_routes import _render_dataset_new


def dataset_new_get():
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
