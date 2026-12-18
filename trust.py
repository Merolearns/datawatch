"""Trust and control routes: contract edit/versions/clone/delete, retention,
account management (password, export, delete), and the legal pages.

Authorization is owner-based: every dataset route checks datasets.user_id
against the session user. Workspaces exist in the schema as a readiness
step only; nothing here grants access through membership.
"""

from flask import (
    abort, redirect, render_template, request, session, url_for,
)

import contract_diff
import engine
import redos
import store
import trust_account_routes
import trust_clone_routes
from trust_helpers import (  # noqa: F401  (re-exported for existing callers)
    SESSION_USER_KEYS,
    _parse_bounded_int,
    send_reset_email,
    send_verification_email,
    stamp_session,
    validate_session,
)

# Account/legal routes live in trust_account_routes (track HE); re-exported
# register function for existing callers. Patch trust_account_routes names.
register_account_routes = trust_account_routes.register

# Clone route lives in trust_clone_routes (track JV); re-exported register
# function for existing callers. Patch trust_clone_routes names.
register_clone_routes = trust_clone_routes.register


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

    trust_clone_routes.register(
        app, db_path, login_required, render_dataset, owned)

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

    trust_account_routes.register(
        app, db_path, login_required, confirm_limiter)
