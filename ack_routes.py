"""Dataset acknowledgement routes (track EW).

Extracted verbatim from app.py (the group-rename, warning
acknowledgement, backfill review, and archive route group plus the
dataset page renderer they share) with no behavior change: same
URLs, methods, and endpoint names. Mechanical edits only: the
create_app closure db_path reads current_app.config["DB_PATH"],
route decorators became the explicit register() table below, and
login_required moved to auth.py (app re-exports it).

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint
endpoints and these bare endpoint names predate the extraction;
they are pinned by tests/test_app_routes_ew.py.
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
import store
import suggestions
from auth import login_required


def _issue_create_token():
    # Same issuance as the create_app closure helper in app.py,
    # reading config through current_app.
    return store.issue_create_token(
        current_app.config["SECRET_KEY"], session["user_id"],
        epoch=(
            f"{session.get('session_epoch', '')}:"
            f"{session.get('session_version', 0)}"
        ),
        key_id=current_app.config.get(
            "SECRET_KEY_ID", store.DEFAULT_KEY_ID))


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



@login_required
def dataset_accept_group_rename(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        run_id = int(request.form.get("run_id", ""))
    except ValueError:
        run_id = None
    try:
        rule_index = int(request.form.get("rule_index", ""))
    except ValueError:
        rule_index = -1
    try:
        contract_version_id = int(
            request.form.get("contract_version_id", "")
        )
    except ValueError:
        contract_version_id = None
    action = request.form.get("action", "accept")
    common = {
        "list_name": request.form.get("list_name", "") or None,
        "rule_index": rule_index,
        "expected": request.form.get("expected", ""),
        "arrived": request.form.get("arrived", ""),
        "run_id": run_id,
        "contract_version_id": contract_version_id,
    }
    if action == "dismiss":
        _version, error = store.dismiss_group_rename(
            current_app.config["DB_PATH"], dataset_id, session["user_id"], **common
        )
    elif action in ("accept", "accept_both"):
        transition_deliveries = transition_days = None
        if action == "accept_both":
            try:
                amount = int(
                    request.form.get("transition_amount", "")
                )
            except ValueError:
                amount = None
            unit = request.form.get("transition_unit", "")
            if unit == "deliveries":
                transition_deliveries = amount
            elif unit == "days":
                transition_days = amount
            else:
                amount = None
            if amount is None:
                return render_dataset(
                    dataset,
                    "Pick how long both names stay: a number "
                    "of deliveries or a number of days.",
                ), 400
        _version, error = store.accept_group_rename(
            current_app.config["DB_PATH"],
            dataset_id,
            session["user_id"],
            transition_deliveries=transition_deliveries,
            transition_days=transition_days,
            **common,
        )
    else:
        return render_dataset(
            dataset, "Pick accept, accept both, or dismiss."
        ), 400
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#group-renames"
    )

@login_required
def dataset_acknowledge_warning(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        run_id = int(request.form.get("run_id", ""))
    except ValueError:
        run_id = None
    # value_scope=all acknowledges every value for the column
    # and rule; value_scope=value only the exact value shown.
    # group_scope=group acknowledges one named group's
    # warnings under a grouped rule (column carries the
    # group-by column); group_scope=all is the whole rule.
    group = None
    column_name = request.form.get("column", "")
    if request.form.get("group_scope") == "group":
        group = request.form.get("group", "")
        column_name = request.form.get("group_by", "")
        value = None
    else:
        value = (
            None
            if request.form.get("value_scope") == "all"
            else request.form.get("value", "")
        )
    _ack_id, error = store.create_warning_acknowledgement(
        current_app.config["DB_PATH"],
        dataset_id,
        session["user_id"],
        column_name,
        request.form.get("rule", ""),
        value=value,
        group=group,
        rule_fingerprint=(
            request.form.get("rule_fingerprint") or None
        ),
        note=request.form.get("note", ""),
        scope=request.form.get("scope", ""),
        run_id=run_id,
        materiality_percent=request.form.get(
            "materiality_percent", ""
        ),
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_revoke_acknowledgement(dataset_id, ack_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    if not store.revoke_warning_acknowledgement(
        current_app.config["DB_PATH"], ack_id, dataset_id, session["user_id"]
    ):
        return render_dataset(
            dataset,
            "That acknowledgement is no longer active.",
        ), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_raise_acknowledgement_ceiling(dataset_id, ack_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        ceiling = int(request.form.get("ceiling", ""))
    except ValueError:
        ceiling = None
    _ok, error = store.raise_acknowledgement_ceiling(
        current_app.config["DB_PATH"], ack_id, dataset_id, session["user_id"], ceiling
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_renew_acknowledgement(dataset_id, ack_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    _ok, error = store.renew_acknowledgement(
        current_app.config["DB_PATH"], ack_id, dataset_id, session["user_id"]
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_raise_acknowledgement_deviation_bound(
    dataset_id, ack_id
):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    _ok, error = store.raise_acknowledgement_deviation_bound(
        current_app.config["DB_PATH"], ack_id, dataset_id, session["user_id"],
        request.form.get("deviation_bound", ""),
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_set_acknowledgement_materiality(dataset_id, ack_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    _ok, error = store.set_acknowledgement_materiality(
        current_app.config["DB_PATH"], ack_id, dataset_id, session["user_id"],
        request.form.get("materiality_percent", ""),
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_set_ack_aggregate_cap(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    raw = request.form.get("aggregate_cap", "").strip()
    if raw == "":
        cap = None
    else:
        try:
            cap = int(raw)
        except ValueError:
            cap = -1
    _ok, error = store.set_ack_aggregate_cap(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], cap
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
    )

@login_required
def dataset_set_ack_aggregate_deviation_cap(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    raw = request.form.get(
        "aggregate_deviation_cap", ""
    ).strip()
    _ok, error = store.set_ack_aggregate_deviation_cap(
        current_app.config["DB_PATH"], dataset_id, session["user_id"],
        raw if raw else None,
    )
    if error:
        return render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-acknowledgements"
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



def register(app):
    app.add_url_rule('/datasets/<int:dataset_id>/group-renames', endpoint='dataset_accept_group_rename',
                     view_func=dataset_accept_group_rename, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements', endpoint='dataset_acknowledge_warning',
                     view_func=dataset_acknowledge_warning, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/revoke', endpoint='dataset_revoke_acknowledgement',
                     view_func=dataset_revoke_acknowledgement, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/ceiling', endpoint='dataset_raise_acknowledgement_ceiling',
                     view_func=dataset_raise_acknowledgement_ceiling, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/renew', endpoint='dataset_renew_acknowledgement',
                     view_func=dataset_renew_acknowledgement, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/deviation-bound', endpoint='dataset_raise_acknowledgement_deviation_bound',
                     view_func=dataset_raise_acknowledgement_deviation_bound, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/materiality', endpoint='dataset_set_acknowledgement_materiality',
                     view_func=dataset_set_acknowledgement_materiality, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/aggregate-cap', endpoint='dataset_set_ack_aggregate_cap',
                     view_func=dataset_set_ack_aggregate_cap, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/aggregate-deviation-cap', endpoint='dataset_set_ack_aggregate_deviation_cap',
                     view_func=dataset_set_ack_aggregate_deviation_cap, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/backfill-confirm', endpoint='dataset_confirm_backfill',
                     view_func=dataset_confirm_backfill, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/backfill-adjust', endpoint='dataset_adjust_backfill',
                     view_func=dataset_adjust_backfill, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/backfill-rollback', endpoint='dataset_rollback_backfill',
                     view_func=dataset_rollback_backfill, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/warning-acknowledgements/<int:ack_id>/review-snooze', endpoint='dataset_snooze_review',
                     view_func=dataset_snooze_review, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/archive', endpoint='dataset_archive',
                     view_func=dataset_archive, methods=['POST'])
    app.add_url_rule('/datasets/<int:dataset_id>/unarchive', endpoint='dataset_unarchive',
                     view_func=dataset_unarchive, methods=['POST'])
