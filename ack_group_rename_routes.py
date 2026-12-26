"""Dataset group-rename accept view body (track SX).

Extracted verbatim from ack_routes.py (the group-rename accept
and dismiss view body) with no behavior change: same URLs,
methods, and endpoint names. The body is undecorated here; the
thin login_required wrapper stays in ack_routes because the
track EW route pins require the registered view to keep the
ack_routes module home, so ack_routes registers its wrapper and
it delegates to this body.

Patch asymmetry: the body resolves store and render_dataset
through this module's bindings, so patching them on ack_routes
no longer affects the body; patch ack_group_rename_routes
instead (zero existing sites, grep-verified). The ack_routes
wrapper is the login and registration seam.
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
from dataset_render import render_dataset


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
