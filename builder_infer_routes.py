"""Dataset inference route and builder page renderer (track IF).

Extracted verbatim from builder_routes.py: the dataset
inference POST view plus the builder page renderer and its
template/example draft and error-target helpers, which the
resident dataset_new view in builder_routes.py also uses and
imports back from here. builder_routes.register() still
registers the route in the original order with the same URL,
method, and bare endpoint name, and builder_routes
re-exports every moved name identically, so callers are
unchanged. Patch builder_infer_routes for moved behavior.
"""

import csv
import re
import time

from flask import current_app, render_template, request, session

import checker
import datasets
import engine
import events
import onboarding
import route_helpers
import store
from builder_forms import ORDERS_CONTRACT, _list_rows, _rule_rows

_measurement_emit = route_helpers.measurement_emit
_issue_create_token = route_helpers.issue_create_token


def _template_draft(slug, variant="full"):
    tpl = checker.TEMPLATES.get(slug)
    if tpl is None:
        return None
    required = checker.template_required_columns(slug) or []
    return {
        "slug": slug,
        "name": tpl["name"],
        "vendor": tpl["vendor"],
        "source": tpl["source"],
        "summary": tpl["summary"],
        "columns": len(tpl["columns"]),
        "required_columns": len(required),
        "variant": variant,
        "variant_columns": (
            len(required) if variant == "required" else len(tpl["columns"])
        ),
        "has_custom_checks": bool(tpl.get("checks")),
    }

def _example_draft(slug):
    ex = checker.EXAMPLES.get(slug)
    if ex is None:
        return None
    return {
        "slug": slug,
        "name": ex["name"],
        "summary": ex["summary"],
        "columns": len(ex["columns"]),
    }

def _builder_error_target(error, prefill):
    """Field id an error-summary link should jump to.

    Keyboard users land on the summary after a failed save;
    the link must take them to the field that needs fixing,
    not leave them tabbing through the whole builder.
    """
    if not error:
        return None
    names = [str(col.get("name") or "")
             for col in (prefill or [])]
    match = re.search(r"Column '([^']+)' is listed twice",
                      error)
    if match:
        hits = [i for i, name in enumerate(names)
                if name == match.group(1)]
        if len(hits) > 1:
            return f"col-name-{hits[1] + 1}"
        if hits:
            return f"col-name-{hits[0] + 1}"
    match = re.match(r"([^:]{1,80}): ", error)
    if match and match.group(1) in names:
        return f"col-name-{names.index(match.group(1)) + 1}"
    if "at least one column" in error:
        return "add-col"
    if "template" in error.lower():
        return "template_pick"
    if "example" in error.lower():
        return "example_pick"
    if "Upload one" in error or "inferred a lot" in error:
        return "inference_file"
    if "name" in error.lower():
        return "dataset_name"
    # Unmapped errors get no field link: a confident link
    # to the wrong field is worse than none.
    return None


def _render_dataset_new(
    error=None,
    prefill=None,
    prefill_rules=None,
    prefill_lists=None,
    dataset_name="orders",
    draft=None,
    contract_origin="manual",
    inference_name="",
    inference_text="",
    template_slug="",
    template_variant="full",
    example_slug="",
    status=200,
    error_link=None,
    create_token=None,
):
    if template_variant not in checker.TEMPLATE_VARIANTS:
        template_variant = "full"
    columns = prefill or ORDERS_CONTRACT["columns"]
    return render_template(
        "dataset_new.html",
        error=error,
        error_link=error_link,
        error_target=_builder_error_target(error, columns),
        prefill=columns,
        prefill_rules=_rule_rows(prefill_rules),
        prefill_lists=_list_rows(prefill_lists),
        dataset_name=dataset_name,
        draft=draft,
        contract_origin=contract_origin,
        inference_name=inference_name,
        inference_text=inference_text,
        templates=checker.TEMPLATES,
        template_slug=template_slug,
        template_variant=template_variant,
        template_draft=_template_draft(template_slug, template_variant),
        examples=checker.EXAMPLES,
        example_slug=example_slug,
        example_draft=_example_draft(example_slug),
        create_token=create_token or _issue_create_token(),
    ), status

def dataset_infer():
    inference_name = request.form.get("inference_name", "").strip()
    inference_text = request.form.get("inference_text", "")
    uploaded = request.files.get("inference_file")
    has_upload = bool(uploaded and uploaded.filename)
    has_paste = bool(inference_text.strip())
    preserved_text = (
        inference_text if len(inference_text) <= 20_000 else ""
    )
    if has_upload == has_paste:
        return _render_dataset_new(
            error="Upload one CSV, XLSX, JSON, or NDJSON file, or paste CSV or JSON text.",
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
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
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=400,
        )
    now = time.time()
    recent = [
        hit
        for hit in session.get("inference_times", [])
        if isinstance(hit, (int, float)) and hit > now - 3600
    ]
    if len(recent) >= current_app.config.get("INFERENCE_RATE_LIMIT", 20):
        return _render_dataset_new(
            error=(
                "You have inferred a lot of drafts this hour. "
                "Wait a while, then try again."
            ),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=429,
        )
    session["inference_times"] = recent + [now]
    try:
        if has_upload:
            contract, draft = onboarding.infer_from_upload(
                uploaded.filename,
                uploaded.read(),
                inference_name or None,
            )
        else:
            contract, draft = onboarding.infer_from_paste(
                inference_text,
                inference_name or None,
            )
    except engine.ValidationBusy as exc:
        return _render_dataset_new(
            error=str(exc),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=429,
        )
    except (ValueError, csv.Error) as exc:
        return _render_dataset_new(
            error=str(exc),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=400,
        )
    _measurement_emit(
        "contract_draft_inferred",
        {
            "file_type": draft["file_type"],
            "row_bucket": events.rows_bucket(draft["rows"]),
            "column_count_bucket": events.columns_bucket(
                draft["columns"]
            ),
        },
    )
    return _render_dataset_new(
        prefill=contract["columns"],
        dataset_name=contract["name"],
        draft=draft,
        contract_origin="inferred",
    )
