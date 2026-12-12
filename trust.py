"""Trust and control routes: contract edit/versions/clone/delete, retention,
account management (password, export, delete), and the legal pages.

Authorization is owner-based: every dataset route checks datasets.user_id
against the session user. Workspaces exist in the schema as a readiness
step only; nothing here grants access through membership.
"""

import json
import time

from flask import Response, abort, redirect, render_template, request, session, url_for

import auth
import engine
import recurring
import store

SESSION_USER_KEYS = ("user_id", "username", "session_version", "user_created_at", "session_epoch")


def stamp_session(user):
    """Bind the login to the account and its current password generation."""
    session["session_version"] = user["session_version"]
    session["user_created_at"] = user["created_at"]
    session["session_epoch"] = user["session_epoch"]


def validate_session(db_path):
    def _check():
        user_id = session.get("user_id")
        if not user_id:
            return
        user = store.get_user_by_id(db_path, user_id)
        if (
            user is None
            or not user["session_epoch"]
            or session.get("session_epoch") != user["session_epoch"]
            or session.get("session_version") != user["session_version"]
            or session.get("user_created_at") != user["created_at"]
        ):
            # Other keys (a pending checker token, rate-limit times) survive.
            for key in SESSION_USER_KEYS:
                session.pop(key, None)

    return _check


def _parse_bounded_int(raw, low, high):
    try:
        value = int((raw or "").strip())
    except ValueError:
        return None
    return value if low <= value <= high else None


def register_routes(
    app, db_path, login_required, parse_contract_form, render_dataset, confirm_limiter
):
    # confirm_limiter is an app.LoginRateLimiter keyed by user id: 5 wrong
    # current-password confirmations in 15 minutes lock both account forms.
    # Like the login limiter it is in-memory and per-process, which is sound
    # only because production runs a single gunicorn worker.
    def owned(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        return dataset

    def edit_page(dataset, error=None, status=200):
        columns = dataset["contract"]["columns"]
        try:
            engine.validate_contract(dataset["contract"])
        except ValueError as exc:
            error = error or f"Replace the legacy contract to edit this dataset. {exc}"
            columns = []
            status = 400
        return render_template(
            "dataset_new.html",
            error=error,
            prefill=columns,
            dataset_name=dataset["name"],
            edit_dataset=dataset,
        ), status

    @app.route("/datasets/<int:dataset_id>/edit", methods=["GET", "POST"])
    @login_required
    def dataset_edit(dataset_id):
        dataset = owned(dataset_id)
        if request.method == "GET":
            return edit_page(dataset)
        contract, error = parse_contract_form(request.form)
        if error:
            return edit_page(dataset, error, 400)
        if not contract["columns"]:
            return edit_page(dataset, "A dataset needs at least one column.", 400)
        new_no = store.update_dataset_contract(
            db_path,
            dataset_id,
            session["user_id"],
            contract["name"],
            contract,
            request.form.get("change_summary"),
        )
        if new_no is None:
            abort(404)
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    @app.route("/datasets/<int:dataset_id>/clone", methods=["POST"])
    @login_required
    def dataset_clone(dataset_id):
        try:
            new_id = store.clone_dataset(
                db_path, dataset_id, session["user_id"], request.form.get("new_name")
            )
        except ValueError as exc:
            return render_dataset(owned(dataset_id), str(exc)), 400
        if new_id is None:
            abort(404)
        return redirect(url_for("dataset_detail", dataset_id=new_id))

    @app.route("/datasets/<int:dataset_id>/delete", methods=["GET", "POST"])
    @login_required
    def dataset_delete(dataset_id):
        dataset = owned(dataset_id)
        if request.method == "GET":
            return render_template("dataset_delete.html", dataset=dataset)
        if not store.delete_dataset(db_path, dataset_id, session["user_id"]):
            abort(404)
        return redirect(url_for("dashboard"))

    @app.route("/datasets/<int:dataset_id>/retention", methods=["POST"])
    @login_required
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

    def account_page(error=None, message=None, status=200):
        # One account page for both tracks: recurring.render_account_page
        # supplies identity, usage, API keys, and no-store headers.
        return recurring.render_account_page(
            error=error, message=message, status=status
        )

    # GET /account itself is recurring.account; the POST routes below
    # render the same page through account_page.

    def confirm_password(user, password, wrong_message):
        """Check the current password under the per-user limiter. Returns an
        error response, or None once the password is proven correct."""
        if confirm_limiter.is_locked(user["id"]):
            return account_page(
                "Too many wrong password attempts. Try again in 15 minutes.",
                status=429,
            )
        if not auth.verify_password(password, user["password_hash"]):
            confirm_limiter.record_failure(user["id"])
            return account_page(wrong_message, status=400)
        confirm_limiter.reset(user["id"])
        return None

    @app.route("/account/password", methods=["POST"])
    @login_required
    def account_password():
        user = store.get_user_by_id(db_path, session["user_id"])
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        error = confirm_password(user, current, "Current password is wrong.")
        if error:
            return error
        if not auth.valid_new_password(new):
            return account_page(auth.NEW_PASSWORD_ERROR, status=400)
        if new != request.form.get("confirm_password", ""):
            return account_page("New passwords do not match.", status=400)
        if new == current:
            return account_page(
                "New password must be different from the current one.", status=400
            )
        session["session_version"] = store.change_password(
            db_path, user["id"], auth.hash_password(new)
        )
        return account_page(
            message="Password changed. Other signed-in sessions have been signed out."
        )

    @app.route("/account/export")
    @login_required
    def account_export():
        data = store.export_account(db_path, session["user_id"])
        return Response(
            json.dumps(data, indent=2),
            mimetype="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="datawatch-export.json"',
                "Cache-Control": "no-store",
            },
        )

    @app.route("/account/delete", methods=["POST"])
    @login_required
    def account_delete():
        user = store.get_user_by_id(db_path, session["user_id"])
        if request.form.get("confirm") != "yes":
            return account_page(
                "Tick the box to confirm you want to delete your account.", status=400
            )
        error = confirm_password(
            user, request.form.get("password", ""), "Password is wrong. Nothing was deleted."
        )
        if error:
            return error
        store.delete_account(db_path, user["id"])
        token = session.get("pending_contract_token")
        if isinstance(token, str):
            # Discard the pending checker contract with the session.
            store.take_pending_contract(db_path, token, time.time())
        session.clear()
        return redirect(url_for("dashboard"))

    @app.route("/privacy")
    def privacy():
        return render_template("privacy.html")

    @app.route("/terms")
    def terms():
        return render_template("terms.html")
