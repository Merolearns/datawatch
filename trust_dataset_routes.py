"""Dataset delete and retention routes extracted from trust.py (track PM).

register() wires both routes with the resident owned() helper and
render_dataset injected, preserving URLs, methods, endpoints, and order.
Patch trust_dataset_routes names for the moved views; trust re-exports
register_dataset_routes identically.
"""

from flask import (
    abort, redirect, render_template, request, session, url_for,
)

import store
from trust_helpers import _parse_bounded_int


def register(app, db_path, login_required, render_dataset, owned):
    def dataset_delete(dataset_id):
        dataset = owned(dataset_id)
        if request.method == "GET":
            return render_template("dataset_delete.html", dataset=dataset)
        if not store.delete_dataset(db_path, dataset_id, session["user_id"]):
            abort(404)
        return redirect(url_for("dashboard"))

    def dataset_retention(dataset_id):
        dataset = owned(dataset_id)
        mode = request.form.get("retention_mode", "all")
        max_runs = days = None
        if mode == "runs":
            max_runs = _parse_bounded_int(request.form.get("retention_runs"), 1, 10000)
            if max_runs is None:
                return render_dataset(
                    dataset, "Keep last N runs must be a whole number from 1 to 10000."
                )
        elif mode == "days":
            days = _parse_bounded_int(request.form.get("retention_days"), 1, 3650)
            if days is None:
                return render_dataset(
                    dataset, "Keep runs for N days must be a whole number from 1 to 3650."
                )
        elif mode != "all":
            return render_dataset(dataset, "Pick a valid retention setting.")
        store.set_retention(db_path, dataset_id, session["user_id"], max_runs, days)
        store.prune_runs(db_path, dataset_id)
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    app.add_url_rule(
        "/datasets/<int:dataset_id>/delete",
        view_func=login_required(dataset_delete),
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/datasets/<int:dataset_id>/retention",
        view_func=login_required(dataset_retention),
        methods=["POST"],
    )
