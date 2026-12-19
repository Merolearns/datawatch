"""Dataset acknowledgement action routes (track MB).

Extracted verbatim from ack_routes.py (the per-acknowledgement
revoke, ceiling, renew, deviation-bound, and materiality route
group) with no behavior change: same URLs, methods, and endpoint
names. ack_routes re-exports every moved name and its register()
table is unchanged, so callers are unchanged. Patch
ack_action_routes for the moved names; rebinding
ack_routes.<name> does not affect leaf-internal calls.
"""

from flask import (
    abort,
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import store
from ack_review_routes import render_dataset
from auth import login_required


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
