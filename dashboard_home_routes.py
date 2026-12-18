"""Dashboard home routes (track IT).

Extracted verbatim from dashboard_routes.py with no behavior
change: the dashboard renderer, beta reminder dismiss, the
dashboard view, and the sample dataset create/delete views.
dashboard_routes re-exports every name identically and keeps
registration, so URLs, methods, endpoint names, and rule
order are unchanged. Patch dashboard_home_routes, not
dashboard_routes, to affect leaf-internal calls.
"""

import csv
import time

from flask import (
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import checker
import engine
import events
import health
import onboarding
import pilot
import route_helpers
import store

_issue_create_token = route_helpers.issue_create_token


def _render_dashboard(
    error=None, status=200, search="", status_filter="all", tag_filter="",
    error_link=None, import_text="", import_filename="",
):
    if status_filter not in health.STATUS_FILTERS:
        status_filter = "all"
    search = (search or "").strip()[:120]
    # An unnormalizable tag filter matches nothing rather than
    # silently widening to every dataset: the sentinel can never
    # be a stored tag. The raw text is kept for display only.
    raw_tag = (tag_filter or "").strip()
    normalized_tag = store.normalize_tag(raw_tag)
    tag_filter = normalized_tag or ("\x00" if raw_tag else "")
    datasets = health.sort_health(
        store.dataset_health(current_app.config["DB_PATH"], session["user_id"])
    )
    # Search, status, and tag filtering run server-side over the
    # bounded health query (the account dataset quota caps rows).
    visible_datasets = health.filter_health(
        datasets, search, status_filter, tag_filter
    )
    all_tags = sorted(
        {tag for dataset in datasets for tag in dataset.get("tags", [])}
    )
    recent_runs = store.latest_runs(current_app.config["DB_PATH"], session["user_id"])
    alerts = store.list_alerts(current_app.config["DB_PATH"], session["user_id"], limit=50)
    recent_alerts = [a for a in alerts if not a["acknowledged"]][:5]
    sample_dataset = next(
        (dataset for dataset in datasets if dataset.get("is_sample")), None
    )
    sample_run = None
    if sample_dataset:
        sample_run = next(
            (
                run
                for run in recent_runs
                if run["dataset_id"] == sample_dataset["id"]
            ),
            None,
        )
    return render_template(
        "dashboard.html",
        datasets=visible_datasets,
        total_datasets=len(datasets),
        search=search,
        status_filter=status_filter,
        tag_filter=normalized_tag or raw_tag[:40],
        all_tags=all_tags,
        filtering=bool(search) or status_filter != "all" or bool(raw_tag),
        recent_runs=recent_runs,
        unread_alerts=store.unread_alert_count(current_app.config["DB_PATH"], session["user_id"]),
        recent_alerts=recent_alerts,
        sample_dataset=sample_dataset,
        sample_run=sample_run,
        error_link=error_link,
        import_text=import_text,
        import_filename=import_filename,
        beta_state=_beta_state_with_dismiss(),
        problem_count=health.problem_count(datasets),
        first_dataset=datasets[0] if datasets else None,
        import_token=_issue_create_token(),
        error=error,
    ), status


def _beta_state_with_dismiss():
    state = pilot.beta_acceptance_state(
        current_app.config["DB_PATH"], session["user_id"],
        session.get("username"),
        created_at=(store.get_user_by_id(
            current_app.config["DB_PATH"], session["user_id"]) or {}
        ).get("created_at"))
    # Session-only dismiss: hides this reminder level for
    # this sign-in session; escalation or a new session
    # shows it again. Never permanent before the deadline,
    # and never hides the blocked notice past it.
    # Scoped to account + deadline + level, derived
    # server-side: a client cannot pre-dismiss a future
    # level, and switching accounts cannot suppress the
    # next account reminder. Logout clears the session.
    state["reminder_dismissed"] = bool(
        state.get("grandfathered")
        and not state.get("past_deadline")
        and session.get("beta_reminder_dismissed")
        == [session["user_id"], state.get("deadline"),
            state.get("reminder_level")])
    return state


def beta_reminder_dismiss():
    state = pilot.beta_acceptance_state(
        current_app.config["DB_PATH"], session["user_id"],
        session.get("username"),
        created_at=(store.get_user_by_id(
            current_app.config["DB_PATH"], session["user_id"])
            or {}).get("created_at"))
    if state.get("grandfathered") \
            and not state.get("past_deadline"):
        session["beta_reminder_dismissed"] = [
            session["user_id"], state.get("deadline"),
            state.get("reminder_level")]
    return redirect("/")


def dashboard():
    if not session.get("user_id"):
        return checker.landing()
    return _render_dashboard(
        search=request.args.get("q", ""),
        status_filter=request.args.get("status", "all"),
        tag_filter=request.args.get("tag", ""),
    )


def dataset_sample():
    now = time.time()
    recent = [
        hit
        for hit in session.get("sample_creation_times", [])
        if isinstance(hit, (int, float)) and hit > now - 3600
    ]
    if (
        onboarding.find_sample_dataset(current_app.config["DB_PATH"], session["user_id"]) is None
        and len(recent) >= current_app.config.get("SAMPLE_CREATION_RATE_LIMIT", 5)
    ):
        return _render_dashboard(
            "The sample has been created several times this hour. "
            "Try again later, or start from a good file.",
            429,
        )
    try:
        dataset_id, run_id, created, result = onboarding.create_sample_dataset(
            current_app.config["DB_PATH"], session["user_id"]
        )
    except engine.ValidationBusy as exc:
        return _render_dashboard(str(exc), 429)
    except (ValueError, csv.Error) as exc:
        return _render_dashboard(str(exc), 400)
    if created:
        session["sample_creation_times"] = recent + [now]
    if created and result is not None:
        route_helpers.measurement_emit(
            "sample_dataset_created",
            events.result_properties(result),
            dataset_id=dataset_id,
        )
    if run_id is not None:
        return redirect(url_for("run_detail", run_id=run_id))
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))


def dataset_sample_delete(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if (
        dataset is None
        or dataset["user_id"] != session["user_id"]
        or not onboarding.is_sample_dataset(dataset)
    ):
        abort(404)
    if not store.delete_dataset(current_app.config["DB_PATH"], dataset_id, session["user_id"]):
        abort(404)
    return redirect(url_for("dashboard"))
