"""Dataset page renderer (track PX).

Extracted verbatim from ack_review_routes.py (the shared dataset
page renderer) with no behavior change: same template and same
template context. ack_review_routes re-exports render_dataset,
so existing callers (ack_routes, ack_action_routes, and the app
factory through ack_routes) are unchanged. Patch dataset_render
for the renderer body; the review views in ack_review_routes
call the re-exported name in their own module, so patching
ack_review_routes.render_dataset still governs them, as before.
render_dataset pickles under the dataset_render path; old
ack_review_routes-path pickles resolve through the re-export.
"""

from flask import current_app, render_template

import charts
import engine
import route_helpers
import store
import suggestions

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
