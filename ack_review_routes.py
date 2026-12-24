"""Dataset backfill review and archive routes (track IO).

Extracted verbatim from ack_routes.py (the provisional backfill
review, review snooze, and archive route group plus the dataset
page renderer they share) with no behavior change: same URLs,
methods, and endpoint names. ack_routes re-exports every moved
name and its register() table is unchanged, so callers are
unchanged. Patch ack_review_routes for the moved names; rebinding
ack_routes.<name> does not affect leaf-internal calls.

Track PX: render_dataset now lives in dataset_render.py and is
re-exported here; patch dataset_render for the renderer body.
"""

from flask import (
    abort,
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import route_helpers
import store
from auth import login_required
from dataset_render import render_dataset  # noqa: F401  (re-exported; patch dataset_render)

_issue_create_token = route_helpers.issue_create_token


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
