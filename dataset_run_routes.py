"""Dataset run-execution routes (track OH).

Extracted verbatim from dataset_detail_routes.py: the two
views that execute a run on a dataset, one from a fresh
upload, paste, or sample and one re-checking the last stored
delivery. dataset_detail_routes re-exports both view
functions identically, and builder_routes still registers
every route in the original order with the same URLs,
methods, and bare endpoint names, so callers are unchanged.
Patch targets for these two views live here, in
dataset_run_routes, not in dataset_detail_routes. The moved
functions pickle under this module path; old pickles naming
dataset_detail_routes resolve through the re-export.
"""

import csv
import os

from flask import (
    abort,
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import ack_routes
import engine
import monitor
import store

_render_dataset = ack_routes.render_dataset


def dataset_run(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)

    text = None
    xlsx_bytes = None
    json_bytes = None
    filename = None
    source_encoding = None

    sample = request.form.get("sample")
    if sample in ("clean", "dirty"):
        sample_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "data",
            f"sample_orders_{sample}.csv",
        )
        with open(sample_path, encoding="utf-8") as f:
            text = f.read()
        filename = os.path.basename(sample_path)
    elif request.files.get("csv_file") and request.files["csv_file"].filename:
        uploaded = request.files["csv_file"]
        data = uploaded.read()
        filename = uploaded.filename
        # Content decides; a .xlsx/.json name whose content is not
        # that format is refused instead of being decoded as
        # mangled CSV text.
        if engine.is_xlsx_bytes(data):
            xlsx_bytes = data
        elif filename.lower().endswith(".xlsx"):
            return _render_dataset(
                dataset, "That file is not a valid XLSX workbook."
            )
        elif filename.lower().endswith(".csv"):
            try:
                text, source_encoding = engine.decode_text_bytes(data)
            except ValueError as exc:
                return _render_dataset(dataset, str(exc))
        elif engine.sniff_json_kind(data) is not None:
            json_bytes = data
        elif filename.lower().endswith((".json", ".ndjson")):
            return _render_dataset(
                dataset,
                "That file is not valid JSON. Upload a JSON array "
                "of objects or NDJSON (one object per line).",
            )
        else:
            try:
                text, source_encoding = engine.decode_text_bytes(data)
            except ValueError as exc:
                return _render_dataset(dataset, str(exc))
    elif request.form.get("csv_text"):
        pasted = request.form["csv_text"]
        if engine.sniff_json_kind(pasted.encode("utf-8")) is not None:
            json_bytes = pasted.encode("utf-8")
            filename = "pasted.json"
        else:
            text = pasted
            filename = "pasted.csv"

    if text is None and xlsx_bytes is None and json_bytes is None:
        return _render_dataset(
            dataset,
            "Upload a CSV, XLSX, JSON, or NDJSON file, paste CSV "
            "or JSON text, or use a sample.",
        )

    try:
        run_id, _result = monitor.execute_run(
            current_app.config["DB_PATH"], dataset, text, filename, require_data_rows=True,
            xlsx_bytes=xlsx_bytes, json_bytes=json_bytes,
            source_encoding=source_encoding,
        )
    except engine.ValidationBusy as exc:
        return _render_dataset(dataset, str(exc)), 429
    except (ValueError, csv.Error) as exc:
        return _render_dataset(dataset, str(exc))
    return redirect(url_for("run_detail", run_id=run_id))

def dataset_run_now(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    stored = store.get_last_csv(current_app.config["DB_PATH"], dataset_id)
    if stored is None:
        return _render_dataset(
            dataset,
            "Upload or run a file first — there is nothing to re-check yet.",
        )
    try:
        run_id, _result = monitor.execute_run(
            current_app.config["DB_PATH"], dataset, stored["text"], stored["filename"],
            source="scheduled",
        )
    except engine.ValidationBusy as exc:
        return _render_dataset(dataset, str(exc)), 429
    except (ValueError, csv.Error) as e:
        return _render_dataset(dataset, str(e))
    return redirect(url_for("run_detail", run_id=run_id))
