"""Dashboard, contract import/export, digest, alerts, and run
routes (track FE).

Extracted verbatim from app.py with no behavior change: same
URLs, methods, and endpoint names. Mechanical edits only: the
create_app closure db_path reads current_app.config["DB_PATH"],
app.config reads current_app.config, route decorators became
the explicit register tables below, and the create-token and
measurement helpers are the shared route_helpers functions the
closure aliases pointed at (track EZ).

The routes originally sat in two places in create_app (the
dashboard group before the auth routes, the digest/alerts/runs
group after the acknowledgement routes), so registration is
split the same way and rule order is preserved exactly.
app.py re-exports the contract import helpers.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint
endpoints and these bare endpoint names predate the extraction;
they are pinned by tests/test_dashboard_routes_fe.py.
"""

import csv
import io
import json
import re
import time

from flask import (
    Response,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import auth
import builder_routes
import checker
import digest
import engine
import events
import health
import onboarding
import pilot
import print_identity
import recurring
import route_helpers
import store

login_required = auth.login_required
_issue_create_token = route_helpers.issue_create_token

_CONTRACT_COLUMN_KEYS = builder_routes._CONTRACT_COLUMN_KEYS
_keep_contract_key = builder_routes._keep_contract_key
CONTRACT_EXPORT_FORMAT = builder_routes.CONTRACT_EXPORT_FORMAT
CONTRACT_IMPORT_MAX_BYTES = builder_routes.CONTRACT_IMPORT_MAX_BYTES


def _sanitize_contract_name(raw):
    """Dataset name from an import: plain text, no controls, bounded."""
    if not isinstance(raw, str):
        return None
    name = "".join(
        ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127
    ).strip()
    return name[:engine.MAX_NAME] or None


def _parse_contract_import(text):
    """Parse an exported contract JSON into a validated contract.

    Accepts the export envelope or a bare contract object. Embedded
    IDs and unknown keys are dropped, the sample marker never carries
    over, and the result goes through the same validation as builder
    entry, pattern safety included. Returns (contract, error).
    """
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None, "That is not valid JSON."
    if not isinstance(payload, dict):
        return None, "Contract JSON must be an object."
    contract_in = payload.get("contract", payload)
    if not isinstance(contract_in, dict):
        return None, "Contract JSON must contain a contract object."
    columns_in = contract_in.get("columns")
    if not isinstance(columns_in, list) or not columns_in:
        return None, "A contract needs at least one column."
    columns = []
    for column in columns_in:
        if not isinstance(column, dict):
            return None, "Invalid contract column."
        cleaned = {
            key: column.get(key)
            for key in _CONTRACT_COLUMN_KEYS
            if _keep_contract_key(column, key)
        }
        for flag in ("required", "unique"):
            if cleaned[flag] is None:
                cleaned[flag] = False
        if cleaned["type"] is None:
            cleaned["type"] = "string"
        columns.append(cleaned)
    name = _sanitize_contract_name(
        payload.get("name") or contract_in.get("name")
    ) or "Imported contract"
    contract = {"name": name, "columns": columns}
    raw_rules = contract_in.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and checker.cross_rule_keys(rule.get("kind")) is not None
        and not set(rule) <= set(checker.cross_rule_keys(rule.get("kind")))
        for rule in raw_rules
    ):
        # An unknown field inside a known rule could be a newer
        # rule option; dropping it would silently change the
        # rule's meaning, so the import refuses instead.
        return None, (
            "Some cross-field rules could not be imported: a rule "
            "carries fields this version does not understand."
        )
    raw_lists = contract_in.get("expected_lists")
    lists = checker.sanitize_expected_lists(raw_lists)
    if raw_lists is not None and lists != raw_lists:
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect.
        return None, (
            "Some expected group lists could not be imported: "
            "check list names and values against the limits."
        )
    rules = checker.sanitize_cross_rules(
        raw_rules,
        {column["name"] for column in columns},
        set(lists),
    )
    if raw_rules is not None and (
        not isinstance(raw_rules, list) or len(rules) != len(raw_rules)
    ):
        return None, (
            "Some cross-field rules could not be imported: check the "
            f"rule kinds, columns, and the {engine.MAX_CROSS_RULES}-rule "
            "limit."
        )
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=name, check_patterns=True)
    except ValueError as exc:
        return None, str(exc)
    return contract, None


def _render_dashboard(
    error=None, status=200, search="", status_filter="all", tag_filter="",
    error_link=None, import_text="", import_filename="",
):
    if status_filter not in health.STATUS_FILTERS:
        status_filter = "all"
    search = (search or "").strip()[:120]
    # An unnormalizable tag filter matches nothing rather than
    # silently widening to every dataset: the sentinel can never
    # be a stored tag. The raw text is kept for display only.
    raw_tag = (tag_filter or "").strip()
    normalized_tag = store.normalize_tag(raw_tag)
    tag_filter = normalized_tag or ("\x00" if raw_tag else "")
    datasets = health.sort_health(
        store.dataset_health(current_app.config["DB_PATH"], session["user_id"])
    )
    # Search, status, and tag filtering run server-side over the
    # bounded health query (the account dataset quota caps rows).
    visible_datasets = health.filter_health(
        datasets, search, status_filter, tag_filter
    )
    all_tags = sorted(
        {tag for dataset in datasets for tag in dataset.get("tags", [])}
    )
    recent_runs = store.latest_runs(current_app.config["DB_PATH"], session["user_id"])
    alerts = store.list_alerts(current_app.config["DB_PATH"], session["user_id"], limit=50)
    recent_alerts = [a for a in alerts if not a["acknowledged"]][:5]
    sample_dataset = next(
        (dataset for dataset in datasets if dataset.get("is_sample")), None
    )
    sample_run = None
    if sample_dataset:
        sample_run = next(
            (
                run
                for run in recent_runs
                if run["dataset_id"] == sample_dataset["id"]
            ),
            None,
        )
    return render_template(
        "dashboard.html",
        datasets=visible_datasets,
        total_datasets=len(datasets),
        search=search,
        status_filter=status_filter,
        tag_filter=normalized_tag or raw_tag[:40],
        all_tags=all_tags,
        filtering=bool(search) or status_filter != "all" or bool(raw_tag),
        recent_runs=recent_runs,
        unread_alerts=store.unread_alert_count(current_app.config["DB_PATH"], session["user_id"]),
        recent_alerts=recent_alerts,
        sample_dataset=sample_dataset,
        sample_run=sample_run,
        error_link=error_link,
        import_text=import_text,
        import_filename=import_filename,
        beta_state=_beta_state_with_dismiss(),
        problem_count=health.problem_count(datasets),
        first_dataset=datasets[0] if datasets else None,
        import_token=_issue_create_token(),
        error=error,
    ), status

def _beta_state_with_dismiss():
    state = pilot.beta_acceptance_state(
        current_app.config["DB_PATH"], session["user_id"],
        session.get("username"),
        created_at=(store.get_user_by_id(
            current_app.config["DB_PATH"], session["user_id"]) or {}
        ).get("created_at"))
    # Session-only dismiss: hides this reminder level for
    # this sign-in session; escalation or a new session
    # shows it again. Never permanent before the deadline,
    # and never hides the blocked notice past it.
    # Scoped to account + deadline + level, derived
    # server-side: a client cannot pre-dismiss a future
    # level, and switching accounts cannot suppress the
    # next account reminder. Logout clears the session.
    state["reminder_dismissed"] = bool(
        state.get("grandfathered")
        and not state.get("past_deadline")
        and session.get("beta_reminder_dismissed")
        == [session["user_id"], state.get("deadline"),
            state.get("reminder_level")])
    return state

def beta_reminder_dismiss():
    state = pilot.beta_acceptance_state(
        current_app.config["DB_PATH"], session["user_id"],
        session.get("username"),
        created_at=(store.get_user_by_id(
            current_app.config["DB_PATH"], session["user_id"])
            or {}).get("created_at"))
    if state.get("grandfathered") \
            and not state.get("past_deadline"):
        session["beta_reminder_dismissed"] = [
            session["user_id"], state.get("deadline"),
            state.get("reminder_level")]
    return redirect("/")

def dashboard():
    if not session.get("user_id"):
        return checker.landing()
    return _render_dashboard(
        search=request.args.get("q", ""),
        status_filter=request.args.get("status", "all"),
        tag_filter=request.args.get("tag", ""),
    )

def dataset_sample():
    now = time.time()
    recent = [
        hit
        for hit in session.get("sample_creation_times", [])
        if isinstance(hit, (int, float)) and hit > now - 3600
    ]
    if (
        onboarding.find_sample_dataset(current_app.config["DB_PATH"], session["user_id"]) is None
        and len(recent) >= current_app.config.get("SAMPLE_CREATION_RATE_LIMIT", 5)
    ):
        return _render_dashboard(
            "The sample has been created several times this hour. "
            "Try again later, or start from a good file.",
            429,
        )
    try:
        dataset_id, run_id, created, result = onboarding.create_sample_dataset(
            current_app.config["DB_PATH"], session["user_id"]
        )
    except engine.ValidationBusy as exc:
        return _render_dashboard(str(exc), 429)
    except (ValueError, csv.Error) as exc:
        return _render_dashboard(str(exc), 400)
    if created:
        session["sample_creation_times"] = recent + [now]
    if created and result is not None:
        route_helpers.measurement_emit(
            "sample_dataset_created",
            events.result_properties(result),
            dataset_id=dataset_id,
        )
    if run_id is not None:
        return redirect(url_for("run_detail", run_id=run_id))
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))

def dataset_sample_delete(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if (
        dataset is None
        or dataset["user_id"] != session["user_id"]
        or not onboarding.is_sample_dataset(dataset)
    ):
        abort(404)
    if not store.delete_dataset(current_app.config["DB_PATH"], dataset_id, session["user_id"]):
        abort(404)
    return redirect(url_for("dashboard"))


def dataset_contract_export(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    contract = {
        "name": dataset["name"],
        "columns": [
            {
                key: column.get(key)
                for key in _CONTRACT_COLUMN_KEYS
                if _keep_contract_key(column, key)
            }
            for column in dataset["contract"].get("columns", [])
            if isinstance(column, dict)
        ],
    }
    lists = checker.sanitize_expected_lists(
        dataset["contract"].get("expected_lists")
    )
    if dataset["contract"].get("cross_rules"):
        contract["cross_rules"] = checker.sanitize_cross_rules(
            dataset["contract"]["cross_rules"],
            {column["name"] for column in contract["columns"]},
            set(lists),
        )
    if lists:
        contract["expected_lists"] = lists
    payload = {
        "format": CONTRACT_EXPORT_FORMAT,
        "version": 1,
        "name": dataset["name"],
        "contract": contract,
    }
    filename = re.sub(r"[^A-Za-z0-9._-]+", "-", dataset["name"]).strip("-")
    resp = Response(
        json.dumps(payload, indent=2) + "\n",
        mimetype="application/json",
    )
    resp.headers["Content-Disposition"] = (
        f'attachment; filename="{filename or "contract"}-contract.json"'
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp

def dataset_contract_import():
    # Pasted JSON is handed back on every refusal or
    # conflict below, so recovery never means retyping
    # or re-pasting the contract (track BJ). File uploads
    # are not echoed into the textarea.
    pasted = request.form.get("contract_json", "")
    upload = request.files.get("contract_file")
    # Display name only: basename, bounded. The upload
    # itself is never kept, so every refusal below names
    # the file and asks for it again (track BN).
    import_filename = ""
    if upload is not None and upload.filename:
        import_filename = upload.filename.replace(
            "\\", "/").rsplit("/", 1)[-1]
        import_filename = "".join(
            c for c in import_filename
            if c.isprintable() and c not in
            "\u200b\u200c\u200d\u200e\u200f"
            "\u202a\u202b\u202c\u202d\u202e"
            "\u2066\u2067\u2068\u2069\ufeff").strip()
        if len(import_filename) > 120:
            import_filename = (
                import_filename[:60] + "..."
                + import_filename[-57:])
    if upload is not None and upload.filename:
        raw = upload.read(CONTRACT_IMPORT_MAX_BYTES + 1)
        if len(raw) > CONTRACT_IMPORT_MAX_BYTES:
            return _render_dashboard(
                "Contract JSON is larger than the 1 MB limit.", 400,
                import_filename=import_filename)
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return _render_dashboard(
                "Contract file is not UTF-8 text.", 400,
                import_filename=import_filename)
    else:
        text = request.form.get("contract_json", "")
        if len(text.encode("utf-8", "ignore")) > CONTRACT_IMPORT_MAX_BYTES:
            return _render_dashboard(
                "Contract JSON is larger than the 1 MB limit.", 400,
                import_filename=import_filename)
    if not text.strip():
        return _render_dashboard(
            "Choose a contract JSON file or paste the JSON.", 400,
            import_filename=import_filename)
    contract, error = _parse_contract_import(text)
    if error:
        return _render_dashboard(
            f"Could not import contract: {error}", 400,
            import_text=pasted,
            import_filename=import_filename)
    token, refused, unverified = route_helpers.resolve_create_token(
        request.form.get("create_token", ""))
    if refused:
        return _render_dashboard(
            "This account has submitted too many forms "
            "that could not be verified, so this import "
            "was not run and nothing was imported. Wait "
            "15 minutes, then reload this page and "
            "submit the import again.",
            429,
            import_text=pasted,
            import_filename=import_filename,
        )
    try:
        dataset_id, create_state = store.create_dataset_once(
            current_app.config["DB_PATH"], session["user_id"], contract["name"],
            contract, token, kind="import",
            secret=current_app.config["SECRET_KEY"],
            **route_helpers.secret_ring_kwargs(),
        )
    except store.QuotaExceeded as exc:
        return _render_dashboard(
            str(exc), 400, import_text=pasted,
            import_filename=import_filename)
    if create_state == "mismatch":
        original = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
        return _render_dashboard(
            "This import form was already submitted and "
            f"created \u201c{original['name']}\u201d. The "
            "contract in this retry is different, so "
            "nothing was imported. Open that dataset "
            f"from your dashboard (it is at "
            f"/datasets/{dataset_id}), or submit the "
            "import again to create a separate dataset; "
            "the first dataset stays as it is either way."
            + ("" if pasted.strip() else
               " Choose the contract file again first: "
               "uploads are not kept on this page."),
            409,
            error_link=(
                url_for("dataset_detail",
                        dataset_id=dataset_id),
                f"Open \u201c{original['name']}\u201d",
            ),
            import_text=pasted,
            import_filename=import_filename,
        )
    if create_state == "expired":
        return _render_dashboard(
            "This import form was already submitted more "
            "than seven days ago, so it cannot be reused. "
            "Nothing was imported. Check your dashboard "
            "for the dataset it created, or submit the "
            "import again to create a separate dataset.",
            409,
            import_text=pasted,
            import_filename=import_filename,
        )
    if create_state == "gone":
        return _render_dashboard(
            "This import form created a dataset earlier, "
            "but that dataset has since been deleted, so "
            "nothing was restored. Submit the import "
            "again to create a new dataset, or leave "
            "this page to cancel.",
            409,
            import_text=pasted,
            import_filename=import_filename,
        )
    if create_state == "replay":
        return redirect(url_for(
            "dataset_detail", dataset_id=dataset_id,
            notice="already-imported"))
    if unverified:
        return redirect(url_for(
            "dataset_detail", dataset_id=dataset_id,
            notice="unverified-form"))
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))


def register_dashboard(app):
    """Dashboard group, registered where it originally sat."""
    app.add_url_rule(
        "/beta-reminder-dismiss", endpoint="beta_reminder_dismiss",
        view_func=login_required(beta_reminder_dismiss),
        methods=["POST"])
    app.add_url_rule("/", endpoint="dashboard", view_func=dashboard)
    app.add_url_rule(
        "/datasets/sample", endpoint="dataset_sample",
        view_func=login_required(dataset_sample), methods=["POST"])
    app.add_url_rule(
        "/datasets/<int:dataset_id>/sample-delete",
        endpoint="dataset_sample_delete",
        view_func=login_required(dataset_sample_delete),
        methods=["POST"])
    app.add_url_rule(
        "/datasets/<int:dataset_id>/contract.json",
        endpoint="dataset_contract_export",
        view_func=login_required(dataset_contract_export))
    app.add_url_rule(
        "/datasets/import-contract",
        endpoint="dataset_contract_import",
        view_func=login_required(dataset_contract_import),
        methods=["POST"])


def weekly_digest():
    return render_template(
        "digest.html",
        digest=digest.weekly_digest(current_app.config["DB_PATH"], session["user_id"]),
    )

def alerts():
    user_alerts = store.list_alerts(current_app.config["DB_PATH"], session["user_id"])
    datasets = store.list_datasets(current_app.config["DB_PATH"], session["user_id"])
    return render_template(
        "alerts.html",
        alerts=user_alerts,
        has_datasets=bool(datasets),
        first_dataset=datasets[0] if datasets else None,
    )

def alert_acknowledge(alert_id):
    if not store.acknowledge_alert(current_app.config["DB_PATH"], alert_id, session["user_id"]):
        abort(404)
    return redirect(url_for("alerts"))

def run_detail(run_id, new_share_url=None):
    run = store.get_run(current_app.config["DB_PATH"], run_id)
    if run is None:
        abort(404)
    dataset = store.get_dataset(current_app.config["DB_PATH"], run["dataset_id"])
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    previous = store.previous_run_summary(current_app.config["DB_PATH"], run["dataset_id"], run_id)
    return render_template(
        "run.html",
        run=run,
        dataset_name=dataset["name"],
        show_truncated=(run["violations_total"] > 200),
        new_share_url=new_share_url,
        diff=engine.run_diff(run, previous),
        verification_code=print_identity.verification_code(
            run["id"], run["score"], dataset["name"],
            run.get("contract_version_no"), run["created_at"]),
        is_sample=bool(dataset.get("is_sample")),
    )

def run_export(run_id):
    run = store.get_run(current_app.config["DB_PATH"], run_id)
    if run is None:
        abort(404)
    dataset = store.get_dataset(current_app.config["DB_PATH"], run["dataset_id"])
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)

    output = io.StringIO()
    writer = csv.writer(output)
    fields = (
        "row", "rule", "severity", "message", "value", "acknowledged",
    )
    writer.writerow([recurring._csv_safe(field) for field in fields])
    for v in run["violations"]:
        row = [
            "yes" if v.get("acknowledged") else ""
            if field == "acknowledged"
            else v.get(field, "")
            for field in fields
        ]
        writer.writerow([recurring._csv_safe(cell) for cell in row])
    if run["violations_truncated"]:
        writer.writerow(
            ["", "truncated", "", engine.truncation_notice(run), "", ""]
        )

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="run-{run_id}-violations.csv"'
        },
    )

def api_dataset_runs(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    # One extra summary so the oldest listed run still gets its diff.
    summaries = store.run_summaries(current_app.config["DB_PATH"], dataset_id, limit=21)
    runs = []
    for index, summary in enumerate(summaries[:20]):
        previous = summaries[index + 1] if index + 1 < len(summaries) else None
        runs.append({
            "id": summary["id"],
            "filename": summary["filename"],
            "score": summary["score"],
            "errors": summary["errors"],
            "warnings": summary["warnings"],
            "acknowledged_warnings": summary.get(
                "acknowledged_warnings", 0
            ),
            "acknowledgement_excess_warnings": summary.get(
                "acknowledgement_excess_warnings", 0
            ),
            "acknowledgement_aggregate_excess_warnings": (
                summary.get(
                    "acknowledgement_aggregate_excess_warnings", 0
                )
            ),
            "acknowledgement_deviation_excess_warnings": (
                summary.get(
                    "acknowledgement_deviation_excess_warnings", 0
                )
            ),
            "acknowledgement_aggregate_deviation_excess_warnings": (
                summary.get(
                    "acknowledgement_aggregate_deviation_excess_warnings",
                    0,
                )
            ),
            # Precedence counts each excess warning once;
            # guard counts every guard that fired and does
            # not add up to the excess total.
            "acknowledgement_excess_reasons": summary.get(
                "acknowledgement_excess_reasons", {}
            ),
            "acknowledgement_guard_reasons": summary.get(
                "acknowledgement_guard_reasons", {}
            ),
            "total_rows": summary["total_rows"],
            "created_at": summary["created_at"],
            "contract_version_id": summary["contract_version_id"],
            "contract_version_no": summary["contract_version_no"],
            "duplicate_of_run_id": summary.get("duplicate_of_run_id"),
            "diff": engine.run_diff(summary, previous),
        })
    return jsonify(runs)


def register_runs(app):
    """Digest/alerts/runs group, registered where it sat."""
    app.add_url_rule(
        "/digest", endpoint="weekly_digest",
        view_func=login_required(weekly_digest))
    app.add_url_rule(
        "/alerts", endpoint="alerts",
        view_func=login_required(alerts))
    app.add_url_rule(
        "/alerts/<int:alert_id>/acknowledge",
        endpoint="alert_acknowledge",
        view_func=login_required(alert_acknowledge),
        methods=["POST"])
    app.add_url_rule(
        "/runs/<int:run_id>", endpoint="run_detail",
        view_func=login_required(run_detail))
    app.add_url_rule(
        "/runs/<int:run_id>/export", endpoint="run_export",
        view_func=login_required(run_export))
    app.add_url_rule(
        "/api/datasets/<int:dataset_id>/runs",
        endpoint="api_dataset_runs",
        view_func=login_required(api_dataset_runs))
