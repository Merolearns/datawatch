"""Dataset detail and action routes (track GB).

Extracted verbatim from builder_routes.py: the dataset detail
page plus its tags, run, schedule, run-now, alert-rules, and
allowed-values POST routes. builder_routes.register() still
registers every route in the original order with the same
URLs, methods, and bare endpoint names; builder_routes
re-exports these view functions identically so callers are
unchanged. Patch targets for these views live here, in
dataset_detail_routes, not in builder_routes.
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
import suggestions

_render_dataset = ack_routes.render_dataset


def dataset_detail(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    alert_prefill = None
    if request.args.get("suggest") == "1" and not dataset.get("is_sample"):
        suggestion = suggestions.threshold_suggestions(
            store.recent_deliveries(
                current_app.config["DB_PATH"], dataset_id, limit=suggestions.WINDOW
            )
        )
        if suggestion["enough"]:
            alert_prefill = {
                "score_below": suggestion["score_below"],
                "errors_above": suggestion["errors_above"],
            }
    notice = None
    replay_verbs = {
        "already-created": "Already saved",
        "already-imported": "Already imported",
        "already-cloned": "Already cloned",
    }
    replay_verb = replay_verbs.get(request.args.get("notice"))
    if replay_verb:
        notice = (
            f"{replay_verb}. Your earlier submit created "
            f"\u201c{dataset['name']}\u201d, so no duplicate "
            "was made and you are viewing that saved "
            "dataset. Any changes typed after that first "
            "save were not applied. Need a separate copy? "
            "Clone this dataset below or start a new one "
            "from the dashboard."
        )
    if request.args.get("notice") == "unverified-form":
        notice = (
            "Saved. The form you submitted was out of "
            "date, so it could not be checked for a "
            "duplicate submit. If you meant to retry an "
            "earlier save, check your dashboard for a "
            "copy before creating another. Reloading "
            "the form before the next create avoids "
            "this."
        )
    if request.args.get("notice") == "unchanged":
        notice = (
            "Nothing changed: the contract checks exactly "
            "what the current version checks, so no new "
            "version was saved and explicit defaults were "
            "not pinned. This save does not reactivate "
            "warning acknowledgements."
        )
    return _render_dataset(
        dataset, alert_prefill=alert_prefill, notice=notice
    )

def dataset_tags_add(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    raw = request.form.get("tags", "")
    _tags, error = store.add_dataset_tags(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], raw.split(",")
    )
    if error:
        return _render_dataset(dataset, error), 400
    return redirect(url_for("dataset_detail", dataset_id=dataset_id) + "#tags")

def dataset_tags_remove(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    store.remove_dataset_tag(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], request.form.get("tag", "")
    )
    return redirect(url_for("dataset_detail", dataset_id=dataset_id) + "#tags")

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

VALID_INTERVALS = (15, 60, 360, 1440)

def dataset_schedule(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        interval = int(request.form.get("interval_minutes", "").strip())
    except ValueError:
        interval = None
    if interval not in VALID_INTERVALS:
        return _render_dataset(dataset, "Pick a valid interval.")
    enabled = request.form.get("enabled") == "on"
    store.upsert_schedule(current_app.config["DB_PATH"], dataset_id, interval, enabled)
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))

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

def dataset_alert_rules(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    score_raw = (request.form.get("score_below") or "").strip()
    errors_raw = (request.form.get("errors_above") or "").strip()
    warnings_raw = (request.form.get("warnings_above") or "").strip()

    score_below = None
    if score_raw:
        try:
            score_below = float(score_raw)
        except ValueError:
            score_below = None
            return _render_dataset(
                dataset, "Score threshold must be a number between 0 and 100."
            )
        if not 0 <= score_below <= 100:
            return _render_dataset(
                dataset, "Score threshold must be a number between 0 and 100."
            )

    errors_above = None
    if errors_raw:
        try:
            errors_above = int(errors_raw)
        except ValueError:
            return _render_dataset(
                dataset,
                "Error threshold must be a whole number of 0 or more.",
            )
        if errors_above < 0:
            return _render_dataset(
                dataset,
                "Error threshold must be a whole number of 0 or more.",
            )

    warnings_above = None
    if warnings_raw:
        try:
            warnings_above = int(warnings_raw)
        except ValueError:
            return _render_dataset(
                dataset,
                "Warning threshold must be a whole number of 0 or more.",
            )
        if warnings_above < 0:
            return _render_dataset(
                dataset,
                "Warning threshold must be a whole number of 0 or more.",
            )

    store.set_alert_rules(
        current_app.config["DB_PATH"], dataset_id, score_below, errors_above, warnings_above
    )
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))

def dataset_add_allowed_value(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        run_id = int(request.form.get("run_id", ""))
    except ValueError:
        run_id = None
    _version, error = store.add_allowed_value(
        current_app.config["DB_PATH"],
        dataset_id,
        session["user_id"],
        request.form.get("column", ""),
        request.form.get("value", ""),
        run_id=run_id,
    )
    if error:
        return _render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id) + "#warning-values"
    )

# Registered here, where these routes originally sat, so
