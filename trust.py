"""Trust and control routes: contract edit/versions/clone/delete, retention,
account management (password, export, delete), and the legal pages.

Authorization is owner-based: every dataset route checks datasets.user_id
against the session user. Workspaces exist in the schema as a readiness
step only; nothing here grants access through membership.
"""

import json
import secrets
import threading
import time
from collections import deque

from flask import (
    Response, abort, current_app, redirect, render_template,
    request, session, url_for,
)

import auth
import contract_diff
import engine
import mailer
import recurring
import redos
import store

SESSION_USER_KEYS = ("user_id", "username", "session_version", "user_created_at", "session_epoch")


def stamp_session(user):
    """Bind the login to the account and its current password generation."""
    session["session_version"] = user["session_version"]
    session["user_created_at"] = user["created_at"]
    session["session_epoch"] = user["session_epoch"]


def validate_session(db_path):
    def _check():
        # Static assets and the health check never read the session;
        # skip the per-request user lookup for them.
        if request.endpoint in ("static", "healthz", "favicon"):
            return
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
            # Tell the login page why, so a forced sign-out
            # does not read as a breakage or a break-in.
            session["session_invalidated"] = True

    return _check


def _parse_bounded_int(raw, low, high):
    try:
        value = int((raw or "").strip())
    except ValueError:
        return None
    return value if low <= value <= high else None



def send_verification_email(db_path, user):
    """Queue a verification link. Returns True only when a token was
    issued and the mail was accepted for delivery. No-ops (False) when
    email is not enabled, no address is set, or it is already verified,
    so callers can never claim a send that did not happen."""
    if (
        not mailer.is_enabled()
        or not user
        or not user.get("email")
        or user.get("email_verified_at")
    ):
        return False
    token = secrets.token_urlsafe(32)
    if not store.create_email_token(
        db_path, user["id"], "verify", user["email"], token
    ):
        return False
    link = f"{mailer.configured_origin()}/verify-email/{token}"
    return mailer.dispatch(
        user["email"],
        "Verify your DataWatch email",
        "Confirm this email address for your DataWatch account:\n\n"
        f"{link}\n\n"
        "The link works once and expires in 30 minutes. Verification is "
        "needed for password reset by email and email alerts.\n\n"
        "If you did not add this address, ignore this message.",
        kind="verify",
    )


def send_reset_email(db_path, user):
    """Queue a password-reset link to a verified address only."""
    if (
        not mailer.is_enabled()
        or not user
        or not user.get("email")
        or not user.get("email_verified_at")
    ):
        return False
    token = secrets.token_urlsafe(32)
    if not store.create_email_token(
        db_path, user["id"], "reset", user["email"], token
    ):
        return False
    link = f"{mailer.configured_origin()}/password-reset/{token}"
    return mailer.dispatch(
        user["email"],
        "Reset your DataWatch password",
        "Reset the password for your DataWatch account:\n\n"
        f"{link}\n\n"
        "The link works once and expires in 30 minutes. Resetting signs "
        "out every signed-in session.\n\n"
        "If you did not ask for this, ignore this message. Your password "
        "stays unchanged.",
        kind="reset",
    )


def register_routes(
    app, db_path, login_required, parse_contract_form, render_dataset,
    confirm_limiter, rule_rows=None, builder_rule_prefill=None,
    list_rows=None, builder_list_prefill=None, builder_prefill=None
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

    def edit_page(
        dataset, error=None, status=200, prefill_rules=None,
        prefill_lists=None, prefill_columns=None, dry_run=None,
        submitted_name=None,
    ):
        columns = dataset["contract"]["columns"]
        rules = dataset["contract"].get("cross_rules")
        lists = dataset["contract"].get("expected_lists")
        try:
            engine.validate_contract(dataset["contract"])
        except ValueError as exc:
            error = error or f"Replace the legacy contract to edit this dataset. {exc}"
            columns = []
            rules = []
            lists = None
            status = 400
        return render_template(
            "dataset_new.html",
            error=error,
            dry_run=dry_run,
            prefill=(
                prefill_columns
                if prefill_columns is not None
                else columns
            ),
            prefill_rules=(
                prefill_rules
                if prefill_rules is not None
                else (rule_rows(rules) if rule_rows else [])
            ),
            prefill_lists=(
                prefill_lists
                if prefill_lists is not None
                else (list_rows(lists) if list_rows else [])
            ),
            last_delivery_groups=store.latest_group_values(
                db_path, dataset["id"], dataset["contract"]
            ),
            dataset_name=submitted_name or dataset["name"],
            edit_dataset=dataset,
            active_acknowledgements=sum(
                1
                for ack in (
                    store.list_warning_acknowledgements(
                        db_path, dataset["id"], session["user_id"]
                    )
                    or []
                )
                if ack["active"]
            ),
        ), status

    @app.route("/datasets/<int:dataset_id>/edit", methods=["GET", "POST"])
    @login_required
    def dataset_edit(dataset_id):
        dataset = owned(dataset_id)
        if request.method == "GET":
            return edit_page(dataset)
        action = request.form.get("action", "save")
        contract, error = parse_contract_form(request.form)
        submitted_rules = (
            builder_rule_prefill(request.form)
            if builder_rule_prefill
            else None
        )
        submitted_lists = (
            builder_list_prefill(request.form)
            if builder_list_prefill
            else None
        )
        submitted_columns = (
            builder_prefill(request.form) if builder_prefill else None
        )
        submitted_name = (
            request.form.get("dataset_name", "").strip() or None
        )
        if action not in ("save", "dry_run"):
            return edit_page(
                dataset, "Pick save or dry run.", 400,
                submitted_rules, submitted_lists,
                prefill_columns=submitted_columns,
                submitted_name=submitted_name,
            )
        if error:
            return edit_page(
                dataset, error, 400, submitted_rules, submitted_lists,
                prefill_columns=submitted_columns,
                submitted_name=submitted_name,
            )
        if not contract["columns"]:
            return edit_page(
                dataset,
                "A dataset needs at least one column.",
                400,
                submitted_rules,
                submitted_lists,
                prefill_columns=submitted_columns,
                submitted_name=submitted_name,
            )
        if action == "dry_run":
            # Preview only: validate the edited contract against
            # the latest delivery in memory. Nothing is saved,
            # versioned, alerted, or reactivated.
            try:
                dry_run = store.dry_run_latest(
                    db_path, dataset_id, contract
                )
            except engine.ValidationBusy as exc:
                return edit_page(
                    dataset, str(exc), 429,
                    submitted_rules, submitted_lists,
                    prefill_columns=submitted_columns,
                    submitted_name=submitted_name,
                )
            except redos.PatternUnsafeError as exc:
                return edit_page(
                    dataset,
                    f"Dry run stopped: pattern for column "
                    f"{exc.column!r} is unsafe: {exc}. Nothing "
                    "was saved or blocked; simplify the pattern "
                    "and dry run again.",
                    400,
                    submitted_rules, submitted_lists,
                    prefill_columns=submitted_columns,
                    submitted_name=submitted_name,
                )
            except ValueError as exc:
                return edit_page(
                    dataset, str(exc), 400,
                    submitted_rules, submitted_lists,
                    prefill_columns=submitted_columns,
                    submitted_name=submitted_name,
                )
            return edit_page(
                dataset, None, 200,
                submitted_rules, submitted_lists,
                prefill_columns=contract["columns"],
                dry_run=dry_run,
                submitted_name=contract["name"],
            )
        result = store.update_dataset_contract(
            db_path,
            dataset_id,
            session["user_id"],
            contract["name"],
            contract,
            request.form.get("change_summary"),
            return_changed=True,
        )
        if result is None:
            abort(404)
        _new_no, changed = result
        session["builder_saved_draft"] = (
            "datawatch-builder-draft:" + session["username"]
            + f":/datasets/{dataset_id}/edit")
        target = url_for("dataset_detail", dataset_id=dataset_id)
        if not changed:
            target += "?notice=unchanged"
        return redirect(target)

    @app.route("/datasets/<int:dataset_id>/versions/<int:version_no>")
    @login_required
    def dataset_version_diff(dataset_id, version_no):
        dataset = owned(dataset_id)
        versions = store.list_contract_versions(
            db_path, dataset_id, session["user_id"]
        )
        by_no = {v["version_no"]: v for v in versions or []}
        version = by_no.get(version_no)
        if version is None:
            abort(404)
        previous = by_no.get(version_no - 1)
        diff = (
            contract_diff.contract_diff(previous["contract"], version["contract"])
            if previous
            else None
        )
        return render_template(
            "version_diff.html",
            dataset=dataset,
            version=version,
            previous=previous,
            diff=diff,
        )

    def _secret_ring_kwargs():
        # Live cutoff (track BP): past fourteen days the
        # previous secret stops verifying in this running
        # process too, not only at the next restart.
        return {
            "previous_secret":
                store.previous_secret_for_verification(
                    current_app.config["DB_PATH"],
                    current_app.config.get(
                        "SECRET_KEY_PREVIOUS", ""),
                    current_app.config.get(
                        "SECRET_KEY_PREVIOUS_SINCE", ""),
                    override=current_app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE",
                        False),
                    override_until=current_app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE_"
                        "UNTIL", ""),
                    previous_key_id=current_app.config.get(
                        "SECRET_KEY_PREVIOUS_ID",
                        store.DEFAULT_PREVIOUS_KEY_ID)),
            "key_id": current_app.config.get(
                "SECRET_KEY_ID", store.DEFAULT_KEY_ID),
            "previous_key_id": current_app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
        }

    def _stale_legit_clone_token(raw_token):
        secret = current_app.config["SECRET_KEY"]
        user_id = session["user_id"]
        if store.valid_create_token(
                secret, user_id, raw_token,
                **_secret_ring_kwargs()):
            return True
        epoch = session.get("session_epoch", "")
        current = session.get("session_version", 0)
        if not isinstance(current, int):
            return False
        for version in range(current - 1,
                             max(-1, current - 11), -1):
            if store.valid_create_token(
                    secret, user_id, raw_token,
                    epoch=f"{epoch}:{version}",
                    **_secret_ring_kwargs()):
                return True
        return False

    @app.route("/datasets/<int:dataset_id>/clone", methods=["POST"])
    @login_required
    def dataset_clone(dataset_id):
        raw_token = request.form.get("create_token", "")
        epoch = (
            f"{session.get('session_epoch', '')}:"
            f"{session.get('session_version', 0)}"
        )
        token = store.valid_create_token(
            current_app.config["SECRET_KEY"], session["user_id"],
            raw_token, epoch=epoch, **_secret_ring_kwargs(),
        )
        unverified = False
        if raw_token and not token:
            if store.create_token_claimed(
                    db_path, session["user_id"], raw_token):
                # Claimed before a password change: the replay
                # still answers, only unclaimed tokens die.
                token = raw_token
            elif _stale_legit_clone_token(raw_token):
                # Genuinely issued under an older password
                # generation: a stale tab, not an attack.
                unverified = True
                current_app.logger.info(
                    "event=stale_epoch_create_token user_id=%s",
                    session["user_id"])
            else:
                unverified = True
                count = store.record_invalid_create_token(
                    db_path, session["user_id"])
                current_app.logger.warning(
                    "event=invalid_create_token user_id=%s "
                    "count=%s", session["user_id"], count)
                if count > store.INVALID_CREATE_TOKEN_LIMIT:
                    return render_dataset(
                        owned(dataset_id),
                        "This account has submitted too many "
                        "forms that could not be verified, "
                        "so this clone was not made and "
                        "nothing was cloned. Wait 15 "
                        "minutes, then reload this page and "
                        "submit the clone again.",
                    ), 429
        try:
            new_id, create_state = store.clone_dataset_once(
                db_path, dataset_id, session["user_id"],
                request.form.get("new_name"), token,
                secret=current_app.config["SECRET_KEY"],
                **_secret_ring_kwargs(),
            )
        except ValueError as exc:
            return render_dataset(owned(dataset_id), str(exc)), 400
        if create_state == "missing" or new_id is None:
            abort(404)
        source = store.get_dataset(db_path, dataset_id)
        if create_state in ("mismatch", "gone", "expired") \
                and (source is None
                     or source["user_id"] != session["user_id"]):
            # The source is gone, so there is no dataset page
            # to re-render; a plain conflict page still says
            # nothing was created and where to go next.
            created = store.get_dataset(db_path, new_id)
            if created is not None and \
                    created["user_id"] == session["user_id"]:
                link = (
                    url_for("dataset_detail", dataset_id=new_id),
                    f"Open \u201c{created['name']}\u201d",
                )
            else:
                link = ("/", "Return to your datasets")
            return render_template(
                "error.html", status=409,
                title="That clone form cannot be reused",
                message=(
                    "This clone form was already submitted, "
                    "and its source dataset no longer exists, "
                    "so nothing was cloned or restored. "
                    "Check your dashboard for the copy it "
                    "created."),
                link=link,
                focus_heading=True,
            ), 409
        if create_state == "expired":
            return render_dataset(
                owned(dataset_id),
                "This clone form was already submitted more "
                "than seven days ago, so it cannot be "
                "reused. Nothing was cloned. Check your "
                "dashboard for the copy it created, or "
                "submit the clone again to create a "
                "separate copy.",
            ), 409
        if create_state == "mismatch":
            original = store.get_dataset(db_path, new_id)
            return render_dataset(
                owned(dataset_id),
                "This clone form was already submitted and "
                f"created \u201c{original['name']}\u201d. The "
                "name or contract in this retry is different, "
                "so nothing was cloned. Open that dataset "
                f"from your dashboard (it is at "
                f"/datasets/{new_id}), or submit the clone "
                "again to create a separate copy; the first "
                "copy stays as it is either way.",
                error_link=(
                    url_for("dataset_detail", dataset_id=new_id),
                    f"Open \u201c{original['name']}\u201d",
                ),
            ), 409
        if create_state == "gone":
            return render_dataset(
                owned(dataset_id),
                "This clone form created a dataset earlier, "
                "but that dataset has since been deleted, so "
                "nothing was restored. Submit the clone "
                "again to create a new copy, or leave this "
                "page to cancel.",
            ), 409
        if create_state == "replay":
            return redirect(url_for(
                "dataset_detail", dataset_id=new_id,
                notice="already-cloned"))
        if unverified:
            return redirect(url_for(
                "dataset_detail", dataset_id=new_id,
                notice="unverified-form"))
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

    @app.route("/account/guard-notice/dismiss", methods=["POST"])
    @login_required
    def guard_notice_dismiss():
        store.dismiss_guard_notice(db_path, session["user_id"])
        target = "/"
        referrer = request.referrer or ""
        if referrer:
            from urllib.parse import urlsplit

            parts = urlsplit(referrer)
            if parts.netloc == request.host and parts.path:
                target = parts.path
        return redirect(target)

    @app.route("/account/export")
    @login_required
    def account_export():
        # Optional date range (since/until, ISO date or datetime,
        # UTC, inclusive) and per-list page parameters such as
        # runs_page=2 or audit_log_page=3. Page 1 is the newest
        # page. Invalid values are a plain 400, never a silent
        # full export the owner did not ask for.
        import datetime as _dt

        def _bound(name, end_of_day):
            raw = (request.args.get(name) or "").strip()
            if not raw:
                return None, None
            try:
                if len(raw) == 10:
                    day = _dt.date.fromisoformat(raw)
                    moment = _dt.datetime(
                        day.year, day.month, day.day,
                        tzinfo=_dt.timezone.utc)
                    if end_of_day:
                        moment += _dt.timedelta(days=1)
                        moment -= _dt.timedelta(microseconds=1)
                else:
                    moment = _dt.datetime.fromisoformat(
                        raw.replace("Z", "+00:00"))
                    if moment.tzinfo is None:
                        moment = moment.replace(
                            tzinfo=_dt.timezone.utc)
            except ValueError:
                return None, (
                    f"The {name} date is not a valid date. "
                    "Use YYYY-MM-DD."
                )
            return moment.astimezone(
                _dt.timezone.utc).isoformat(), None

        since, error = _bound("since", False)
        if error:
            return Response(error, status=400,
                            mimetype="text/plain")
        until, error = _bound("until", True)
        if error:
            return Response(error, status=400,
                            mimetype="text/plain")
        if since and until and since > until:
            return Response(
                "The since date is after the until date.",
                status=400, mimetype="text/plain")
        allowed = {"since", "until", "dataset_id"} | {
            f"{name}_page" for name in store.EXPORT_PAGE_SIZES
        }
        unknown = sorted(set(request.args) - allowed)
        if unknown:
            return Response(
                "Unknown export parameter: " + unknown[0] + ".",
                status=400, mimetype="text/plain")
        dataset_id = None
        raw_dataset = (request.args.get("dataset_id") or "").strip()
        if raw_dataset:
            try:
                dataset_id = int(raw_dataset)
            except ValueError:
                dataset_id = 0
            owned = store.get_dataset(db_path, dataset_id) \
                if dataset_id > 0 else None
            if owned is None or \
                    owned["user_id"] != session["user_id"]:
                return Response(
                    "That dataset does not exist in your account.",
                    status=400, mimetype="text/plain")
        pages = {}
        for name in store.EXPORT_PAGE_SIZES:
            raw = request.args.get(f"{name}_page")
            if raw is None or raw.strip() == "":
                continue
            try:
                page = int(raw)
            except ValueError:
                page = 0
            if page < 1 or page > 100_000:
                return Response(
                    f"The {name}_page value must be a whole "
                    "number from 1.",
                    status=400, mimetype="text/plain")
            pages[name] = page
        data = store.export_account(
            db_path, session["user_id"],
            since=since, until=until, pages=pages,
            dataset_id=dataset_id)
        suffix = ""
        if since or until or pages or dataset_id:
            suffix = "-ranged"
        return Response(
            json.dumps(data, indent=2),
            mimetype="application/json",
            headers={
                "Content-Disposition": (
                    'attachment; filename="datawatch-export'
                    + suffix + '.json"'
                ),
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

    @app.route("/account/email", methods=["POST"])
    @login_required
    def account_email():
        user = store.get_user_by_id(db_path, session["user_id"])
        error = confirm_password(
            user,
            request.form.get("password", ""),
            "Password is wrong. Email was not changed.",
        )
        if error:
            return error
        email, email_error = mailer.normalize_email(request.form.get("email", ""))
        if email_error:
            return account_page(email_error, status=400)
        if email == user.get("email"):
            return account_page(message="That is already your email address.")
        try:
            store.set_user_email(db_path, user["id"], email)
        except ValueError:
            return account_page(
                "That email address is already in use by another account.",
                status=400,
            )
        if not email:
            return account_page(message="Email address removed.")
        if not mailer.is_enabled():
            return account_page(
                message="Email saved. Email sending is not enabled yet, so "
                "verification, password reset by email, and email alerts "
                "stay off until it is."
            )
        fresh = store.get_user_by_id(db_path, user["id"])
        if send_verification_email(db_path, fresh):
            return account_page(
                message="Email saved. A verification link was sent to it; "
                "it works once and expires in 30 minutes."
            )
        return account_page(
            message="Email saved, but the verification email could not be "
            "sent right now. Use the resend button in a little while."
        )

    @app.route("/account/email/resend-verification", methods=["POST"])
    @login_required
    def account_email_resend():
        user = store.get_user_by_id(db_path, session["user_id"])
        if not user.get("email"):
            return account_page("Add an email address first.", status=400)
        if user.get("email_verified_at"):
            return account_page(message="Your email is already verified.")
        if not mailer.is_enabled():
            return account_page(
                "Email sending is not enabled yet, so no verification "
                "email can be sent.",
                status=400,
            )
        if send_verification_email(db_path, user):
            return account_page(
                message="A new verification link was sent. Earlier links "
                "no longer work."
            )
        return account_page(
            "Too many verification emails this hour, or sending failed. "
            "Try again later.",
            status=429,
        )

    @app.route("/verify-email/<token>", methods=["GET", "POST"])
    def verify_email(token):
        # GET only shows a confirm button: mail scanners prefetch links
        # and must not burn the single-use token. POST consumes it.
        if request.method == "GET":
            live = store.peek_email_token(db_path, token, "verify")
            return render_template(
                "email.html",
                mode="verify_confirm" if live else "message",
                title="Verify your email",
                message=None
                if live
                else "This verification link is invalid, expired, or already used.",
                token=token,
            )
        row = store.consume_email_token(db_path, token, "verify")
        verified = bool(
            row and store.mark_email_verified(db_path, row["user_id"], row["email"])
        )
        return render_template(
            "email.html",
            mode="message",
            title="Verify your email",
            message="Your email is verified. Password reset by email and "
            "email alerts can now use it."
            if verified
            else "This verification link is invalid, expired, or already used.",
            token=None,
        )

    reset_lock = threading.Lock()
    reset_gate = {"times": deque()}

    @app.route("/password-reset", methods=["GET", "POST"])
    def password_reset_request():
        if not mailer.is_enabled():
            return render_template(
                "email.html",
                mode="reset_unavailable",
                title="Reset your password",
                message=None,
                token=None,
            )
        if request.method == "GET":
            return render_template(
                "email.html",
                mode="reset_request",
                title="Reset your password",
                message=None,
                token=None,
            )
        # Enumeration-safe: the response is identical whether or not a
        # verified account matches, and whether the address is even
        # well formed. Rate limits only stop the send, never change the
        # response.
        now = time.time()
        recent = [hit for hit in session.get("reset_times", []) if hit > now - 3600]
        session["reset_times"] = recent + [now]
        with reset_lock:
            mono = time.monotonic()
            times = reset_gate["times"]
            while times and times[0] <= mono - 3600:
                times.popleft()
            global_ok = len(times) < 120
            if global_ok:
                times.append(mono)
        if len(recent) < 5 and global_ok:
            email, _error = mailer.normalize_email(request.form.get("email", ""))
            if email:
                user = store.get_user_by_email(db_path, email)
                if user and user.get("email_verified_at"):
                    send_reset_email(db_path, user)
        return render_template(
            "email.html",
            mode="message",
            title="Reset your password",
            message="If an account with that verified email exists, a reset "
            "link is on its way. It works once and expires in 30 minutes.",
            token=None,
        )

    @app.route("/password-reset/<token>", methods=["GET", "POST"])
    def password_reset_confirm(token):
        invalid = render_template(
            "email.html",
            mode="message",
            title="Reset your password",
            message="This reset link is invalid, expired, or already used. "
            "Request a new one if you still need it.",
            token=None,
        )
        live = store.peek_email_token(db_path, token, "reset")
        if live is None:
            return invalid
        if request.method == "GET":
            return render_template(
                "email.html",
                mode="reset_form",
                title="Reset your password",
                message=None,
                token=token,
                error=None,
            )
        new = request.form.get("new_password", "")
        error = None
        if not auth.valid_new_password(new):
            error = auth.NEW_PASSWORD_ERROR
        elif new != request.form.get("confirm_password", ""):
            error = "New passwords do not match."
        # No must-differ check here: it would turn the reset form into
        # an oracle for the current password for anyone holding a link.
        if error:
            # A form mistake must not burn the single-use token.
            return render_template(
                "email.html",
                mode="reset_form",
                title="Reset your password",
                message=None,
                token=token,
                error=error,
            ), 400
        row = store.consume_email_token(db_path, token, "reset")
        if row is None or store.get_user_by_id(db_path, row["user_id"]) is None:
            return invalid
        store.change_password(db_path, row["user_id"], auth.hash_password(new))
        store.invalidate_email_tokens(db_path, row["user_id"])
        # Every session, including this browser's, is signed out: the
        # session_version bump rejects other sessions, and clearing here
        # drops any login this browser held.
        session.clear()
        return redirect(url_for("login"))

    @app.route("/privacy")
    def privacy():
        return render_template("privacy.html")

    @app.route("/terms")
    def terms():
        return render_template("terms.html")
