"""Dataset backfill review and archive routes (track IO).

Extracted verbatim from ack_routes.py (the provisional backfill
review, review snooze, and archive route group plus the dataset
page renderer they share) with no behavior change: same URLs,
methods, and endpoint names. ack_routes re-exports every moved
name and its register() table is unchanged, so callers are
unchanged. Patch ack_review_routes for the moved names; rebinding
ack_routes.<name> does not affect leaf-internal calls.
"""

from flask import (
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import charts
import engine
import route_helpers
import store
import suggestions
from auth import login_required

_issue_create_token = route_helpers.issue_create_token


def render_dataset(dataset, error=None, alert_prefill=None,
                    notice=None, error_link=None):
    try:
        engine.validate_contract(dataset["contract"])
    except ValueError as exc:
        error = error or (
            "This legacy contract exceeds current limits and cannot run. "
            f"Edit it to replace the contract. {exc}"
        )
        dataset = dict(dataset)
        columns = dataset["contract"].get("columns", [])
        dataset["contract"] = {"columns": [
            {
                **column,
                "name": engine.shorten(str(column.get("name", "")), engine.MAX_COLUMN_NAME),
                "pattern": engine.shorten(column.get("pattern"), 500),
                "allowed": [
                    engine.shorten(str(value), engine.MAX_ALLOWED_VALUE)
                    for value in (column.get("allowed") or [])[:engine.MAX_ALLOWED]
                ] or None,
            }
            for column in columns[:engine.MAX_COLUMNS]
            if isinstance(column, dict)
        ]}
    runs = store.list_runs(current_app.config["DB_PATH"], dataset["id"])
    trend_svg = charts.score_trend_svg(list(reversed(runs))) if runs else ""
    # Threshold suggestions come from the dataset's own deliveries;
    # the sample dataset never gets one. Applying a suggestion only
    # prefills the form (alert_prefill); saving stays the owner's
    # explicit submit.
    suggestion = None
    if not dataset.get("is_sample"):
        suggestion = suggestions.threshold_suggestions(
            store.recent_deliveries(
                current_app.config["DB_PATH"], dataset["id"], limit=suggestions.WINDOW
            )
        )
    alert_rules = store.get_alert_rules(current_app.config["DB_PATH"], dataset["id"])
    if alert_prefill is not None:
        alert_rules = alert_prefill
    ack_list = (
        store.list_warning_acknowledgements(
            current_app.config["DB_PATH"], dataset["id"], dataset["user_id"]
        )
        or []
    )
    active_acks = [a for a in ack_list if a["active"]]
    ack_cap = {
        "owner_cap": dataset.get("ack_aggregate_cap"),
        "effective_cap": store.ack_aggregate_cap_for(
            dataset.get("ack_aggregate_cap"), active_acks
        ),
        "active_count": len(active_acks),
        "ceiling_exposure": sum(
            a["ceiling"] for a in active_acks
            if a.get("ceiling") is not None
        ),
        "unlimited_count": sum(
            1 for a in active_acks if a.get("ceiling") is None
        ),
        "observed_total": sum(
            a["observed_count"] or 0 for a in active_acks
        ),
        "owner_deviation_cap": dataset.get(
            "ack_aggregate_deviation_cap"
        ),
        "effective_deviation_cap": (
            store._decimal_text(
                store.ack_aggregate_deviation_cap_for(
                    dataset.get(
                        "ack_aggregate_deviation_cap"
                    ),
                    active_acks,
                )
            )
            if store.ack_aggregate_deviation_cap_for(
                dataset.get("ack_aggregate_deviation_cap"),
                active_acks,
            ) is not None else None
        ),
    }
    return render_template(
        "dataset.html",
        dataset=dataset,
        runs=runs,
        trend_svg=trend_svg,
        schedule=store.get_schedule(current_app.config["DB_PATH"], dataset["id"]),
        alert_rules=alert_rules,
        suggestion=suggestion,
        versions=store.list_contract_versions(
            current_app.config["DB_PATH"], dataset["id"], dataset["user_id"], limit=100
        ),
        warning_suggestions=store.warning_allowed_suggestions(
            current_app.config["DB_PATH"], dataset["id"], dataset["contract"]
        ),
        warning_groups=store.latest_warning_groups(
            current_app.config["DB_PATH"], dataset["id"]
        ),
        group_renames=store.group_rename_suggestions(
            current_app.config["DB_PATH"], dataset["id"], dataset["contract"],
            dataset.get("current_contract_version_id"),
        ),
        group_rename_transitions=(
            store.list_group_rename_transitions(
                current_app.config["DB_PATH"], dataset["id"]
            )
        ),
        warning_acknowledgements=(
            ack_list
        ),
        ack_cap=ack_cap,
        ack_cadence=store.ack_cadence_windows(
            current_app.config["DB_PATH"], dataset["id"]
        ),
        refill_queue=store.ack_refill_queue(
            ack_list,
            store.ack_refill_slot_times(
                current_app.config["DB_PATH"], dataset["id"]),
        ),
        tags=store.list_dataset_tags(current_app.config["DB_PATH"], dataset["id"]),
        max_tags=store.MAX_TAGS_PER_DATASET,
        clone_token=_issue_create_token(),
        error=error,
        error_link=error_link,
        notice=notice,
    )

def _ack_provisional_action(dataset_id, ack_id, action):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    if action == "confirm":
        _ok, error = (
            store.confirm_backfill_acknowledgement(
                current_app.config["DB_PATH"], ack_id, dataset_id,
                session["user_id"],
            )
        )
    elif action == "rollback":
        _ok, error = (
            store.rollback_backfill_acknowledgement(
                current_app.config["DB_PATH"], ack_id, dataset_id,
                session["user_id"],
            )
        )
    else:
        ceiling_raw = request.form.get(
            "ceiling", ""
        ).strip()
        bound_raw = request.form.get(
            "deviation_bound", ""
        ).strip()
        try:
            ceiling = (
                int(ceiling_raw) if ceiling_raw else None
            )
        except ValueError:
            ceiling = -1
        _ok, error = (
            store.adjust_backfill_acknowledgement(
                current_app.config["DB_PATH"], ack_id, dataset_id,
                session["user_id"],
                ceiling=ceiling,
                deviation_bound=bound_raw or None,
            )
        )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_confirm_backfill(dataset_id, ack_id):
    return _ack_provisional_action(
        dataset_id, ack_id, "confirm"
    )

@login_required
def dataset_adjust_backfill(dataset_id, ack_id):
    return _ack_provisional_action(
        dataset_id, ack_id, "adjust"
    )

@login_required
def dataset_rollback_backfill(dataset_id, ack_id):
    return _ack_provisional_action(
        dataset_id, ack_id, "rollback"
    )

@login_required
def dataset_snooze_review(dataset_id, ack_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    _ok, error = store.snooze_ack_review_deadline(
        current_app.config["DB_PATH"], ack_id, dataset_id, session["user_id"],
        request.form.get("reason", ""),
    )
    if not _ok:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_archive(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    _ok, error = store.set_dataset_archived(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], True
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
    )

@login_required
def dataset_unarchive(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    _ok, error = store.set_dataset_archived(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], False
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
    )
