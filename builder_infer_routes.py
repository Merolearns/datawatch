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

Track SF moved the builder page renderer and its draft and
error-target helpers into builder_infer_render.py; this
module re-exports them identically and keeps the dataset
inference POST view resident. Patch builder_infer_render for
the renderer and helper bodies; patch builder_infer_routes
for the inference view.
"""

import csv
import time

from flask import current_app, request, session

import datasets
import engine
import events
import onboarding
import route_helpers
import store

_measurement_emit = route_helpers.measurement_emit

# Track SF: the builder page renderer and its template and
# example draft and error-target helpers live in
# builder_infer_render.py and are re-exported here
# identically; builder_routes and the builder new routes
# import them through this module.
from builder_infer_render import (  # noqa: F401
    _builder_error_target,
    _example_draft,
    _render_dataset_new,
    _template_draft,
)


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
