"""Digest, alerts, and run routes (track HU).

Extracted verbatim from dashboard_routes.py with no behavior
change: same URLs, methods, and bare endpoint names, registered
at the same point in create_app through register_runs, which
dashboard_routes re-exports. Patch names here, not in
dashboard_routes, for the moved views.
"""

import csv
import io

from flask import (
    Response,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    session,
    url_for,
)

import auth
import digest
import engine
import print_identity
import recurring
import store

login_required = auth.login_required


def weekly_digest():
    return render_template(
        "digest.html",
        digest=digest.weekly_digest(current_app.config["DB_PATH"], session["user_id"]),
    )

def alerts():
    user_alerts = store.list_alerts(current_app.config["DB_PATH"], session["user_id"])
    datasets = store.list_datasets(current_app.config["DB_PATH"], session["user_id"])
    return render_template(
        "alerts.html",
        alerts=user_alerts,
        has_datasets=bool(datasets),
        first_dataset=datasets[0] if datasets else None,
    )

def alert_acknowledge(alert_id):
    if not store.acknowledge_alert(current_app.config["DB_PATH"], alert_id, session["user_id"]):
        abort(404)
    return redirect(url_for("alerts"))

def run_detail(run_id, new_share_url=None):
    run = store.get_run(current_app.config["DB_PATH"], run_id)
    if run is None:
        abort(404)
    dataset = store.get_dataset(current_app.config["DB_PATH"], run["dataset_id"])
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    previous = store.previous_run_summary(current_app.config["DB_PATH"], run["dataset_id"], run_id)
    return render_template(
        "run.html",
        run=run,
        dataset_name=dataset["name"],
        show_truncated=(run["violations_total"] > 200),
        new_share_url=new_share_url,
        diff=engine.run_diff(run, previous),
        verification_code=print_identity.verification_code(
            run["id"], run["score"], dataset["name"],
            run.get("contract_version_no"), run["created_at"]),
        is_sample=bool(dataset.get("is_sample")),
    )

def run_export(run_id):
    run = store.get_run(current_app.config["DB_PATH"], run_id)
    if run is None:
        abort(404)
    dataset = store.get_dataset(current_app.config["DB_PATH"], run["dataset_id"])
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)

    output = io.StringIO()
    writer = csv.writer(output)
    fields = (
        "row", "rule", "severity", "message", "value", "acknowledged",
    )
    writer.writerow([recurring._csv_safe(field) for field in fields])
    for v in run["violations"]:
        row = [
            "yes" if v.get("acknowledged") else ""
            if field == "acknowledged"
            else v.get(field, "")
            for field in fields
        ]
        writer.writerow([recurring._csv_safe(cell) for cell in row])
    if run["violations_truncated"]:
        writer.writerow(
            ["", "truncated", "", engine.truncation_notice(run), "", ""]
        )

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="run-{run_id}-violations.csv"'
        },
    )

def api_dataset_runs(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    # One extra summary so the oldest listed run still gets its diff.
    summaries = store.run_summaries(current_app.config["DB_PATH"], dataset_id, limit=21)
    runs = []
    for index, summary in enumerate(summaries[:20]):
        previous = summaries[index + 1] if index + 1 < len(summaries) else None
        runs.append({
            "id": summary["id"],
            "filename": summary["filename"],
            "score": summary["score"],
            "errors": summary["errors"],
            "warnings": summary["warnings"],
            "acknowledged_warnings": summary.get(
                "acknowledged_warnings", 0
            ),
            "acknowledgement_excess_warnings": summary.get(
                "acknowledgement_excess_warnings", 0
            ),
            "acknowledgement_aggregate_excess_warnings": (
                summary.get(
                    "acknowledgement_aggregate_excess_warnings", 0
                )
            ),
            "acknowledgement_deviation_excess_warnings": (
                summary.get(
                    "acknowledgement_deviation_excess_warnings", 0
                )
            ),
            "acknowledgement_aggregate_deviation_excess_warnings": (
                summary.get(
                    "acknowledgement_aggregate_deviation_excess_warnings",
                    0,
                )
            ),
            # Precedence counts each excess warning once;
            # guard counts every guard that fired and does
            # not add up to the excess total.
            "acknowledgement_excess_reasons": summary.get(
                "acknowledgement_excess_reasons", {}
            ),
            "acknowledgement_guard_reasons": summary.get(
                "acknowledgement_guard_reasons", {}
            ),
            "total_rows": summary["total_rows"],
            "created_at": summary["created_at"],
            "contract_version_id": summary["contract_version_id"],
            "contract_version_no": summary["contract_version_no"],
            "duplicate_of_run_id": summary.get("duplicate_of_run_id"),
            "diff": engine.run_diff(summary, previous),
        })
    return jsonify(runs)


def register_runs(app):
    """Digest/alerts/runs group, registered where it sat."""
    app.add_url_rule(
        "/digest", endpoint="weekly_digest",
        view_func=login_required(weekly_digest))
    app.add_url_rule(
        "/alerts", endpoint="alerts",
        view_func=login_required(alerts))
    app.add_url_rule(
        "/alerts/<int:alert_id>/acknowledge",
        endpoint="alert_acknowledge",
        view_func=login_required(alert_acknowledge),
        methods=["POST"])
    app.add_url_rule(
        "/runs/<int:run_id>", endpoint="run_detail",
        view_func=login_required(run_detail))
    app.add_url_rule(
        "/runs/<int:run_id>/export", endpoint="run_export",
        view_func=login_required(run_export))
    app.add_url_rule(
        "/api/datasets/<int:dataset_id>/runs",
        endpoint="api_dataset_runs",
        view_func=login_required(api_dataset_runs))
