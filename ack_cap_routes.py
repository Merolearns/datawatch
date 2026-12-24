"""Dataset acknowledgement aggregate-cap setter bodies (track RC).

Extracted verbatim from ack_routes.py (the two aggregate cap
setter view bodies) with no behavior change: same URLs, methods,
and endpoint names. The bodies are undecorated here; the thin
login_required wrappers stay in ack_routes because the track EW
route pins require the registered views to keep the ack_routes
module home, so ack_routes registers its wrappers and they
delegate to these bodies.

Patch asymmetry: the bodies resolve store and render_dataset
through this module's bindings, so patching them on ack_routes
no longer affects the bodies; patch ack_cap_routes instead
(zero existing sites, grep-verified). The ack_routes wrappers
are the login and registration seam.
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
