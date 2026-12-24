"""Dataset contract edit route extracted from trust.py (track QR).

register() wires the edit route with the resident owned() helper and the
builder form callbacks injected, preserving URL, methods, endpoint, and
order. The edit_page helper moved with the view; both stay closures over
the injected arguments, exactly as they were inside trust.register_routes.
Patch trust_edit_routes names for the moved view; trust re-exports
register_edit_routes identically.
"""

from flask import (
    abort, redirect, render_template, request, session, url_for,
)

import engine
import redos
import store


def register(
    app, db_path, login_required, parse_contract_form, owned,
    rule_rows=None, builder_rule_prefill=None, list_rows=None,
    builder_list_prefill=None, builder_prefill=None
):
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

    app.add_url_rule(
        "/datasets/<int:dataset_id>/edit",
        view_func=login_required(dataset_edit),
        methods=["GET", "POST"],
    )
