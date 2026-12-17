"""Dataset builder and detail routes (track EX).

Extracted verbatim from app.py (the
infer/new/detail/tags/run/schedule/alert-rules/allowed-values
route group and the builder page renderer they share; the
builder form helpers moved on to builder_forms.py in track FA
and are re-exported below) with no
behavior change: same URLs, methods, and endpoint names.
Mechanical edits only: the create_app closure db_path reads
current_app.config["DB_PATH"], route decorators became the
explicit register() table below, and the create-token helpers
are local copies reading config through current_app (the
originals stay in app.py for the contract import route, the
same pattern as ack_routes in track EW). app.py re-exports the
builder form helpers for the trust route registration.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint
endpoints and these bare endpoint names predate the extraction;
they are pinned by tests/test_builder_routes_ex.py.
"""

import csv
import os
import re
import time

from flask import (
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import ack_routes
import builder_forms
import checker
import engine
import events
import monitor
import onboarding
import store
import suggestions
from auth import login_required

_render_dataset = ack_routes.render_dataset


def _measurement_emit(event_type, properties, **ids):
    # Same measurement sink as the create_app closure in app.py,
    # reading the database path through current_app so the event
    # lands in the serving app database.
    try:
        ids.setdefault("user_id", session.get("user_id"))
        with events.connect(current_app.config["DB_PATH"]) as conn:
            events.record(conn, event_type, properties, **ids)
    except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
        current_app.logger.warning(
            "measurement failure: %s", type(exc).__name__)



# Builder form helpers live in builder_forms.py (track FA);
# re-exported identically so callers are unchanged.
_col = builder_forms._col
ORDERS_CONTRACT = builder_forms.ORDERS_CONTRACT
_to_limit = builder_forms._to_limit
_parse_contract_form = builder_forms._parse_contract_form
_parse_expected_lists_form = (
    builder_forms._parse_expected_lists_form)
_list_rows = builder_forms._list_rows
_builder_list_prefill = builder_forms._builder_list_prefill
_parse_cross_rules_form = builder_forms._parse_cross_rules_form
_rule_rows = builder_forms._rule_rows
_builder_rule_prefill = builder_forms._builder_rule_prefill
CONTRACT_EXPORT_FORMAT = builder_forms.CONTRACT_EXPORT_FORMAT
CONTRACT_IMPORT_MAX_BYTES = (
    builder_forms.CONTRACT_IMPORT_MAX_BYTES)
_CONTRACT_COLUMN_KEYS = builder_forms._CONTRACT_COLUMN_KEYS
_keep_contract_key = builder_forms._keep_contract_key
_builder_prefill = builder_forms._builder_prefill


def _token_epoch():
    # Folding the session version in means a password
    # change, which bumps it, invalidates every unclaimed
    # token issued before the change.
    return (
        f"{session.get('session_epoch', '')}:"
        f"{session.get('session_version', 0)}"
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

def _issue_create_token():
    return store.issue_create_token(
        current_app.config["SECRET_KEY"], session["user_id"],
        epoch=_token_epoch(),
        key_id=current_app.config.get(
            "SECRET_KEY_ID", store.DEFAULT_KEY_ID))

def _valid_create_token(token):
    return store.valid_create_token(
        current_app.config["SECRET_KEY"], session["user_id"], token,
        epoch=_token_epoch(), **_secret_ring_kwargs())

def _stale_legit_create_token(raw):
    """True when the token was genuinely issued to this
    account but under an older password generation (or
    before epoch binding existed). Such a stale tab is
    legitimate use, not an attack: it creates without
    duplicate protection and never counts toward the
    invalid-token limit."""
    secret = current_app.config["SECRET_KEY"]
    user_id = session["user_id"]
    if store.valid_create_token(
            secret, user_id, raw,
            **_secret_ring_kwargs()):
        return True
    epoch = session.get("session_epoch", "")
    current = session.get("session_version", 0)
    if not isinstance(current, int):
        return False
    for version in range(current - 1,
                         max(-1, current - 11), -1):
        if store.valid_create_token(
                secret, user_id, raw,
                epoch=f"{epoch}:{version}",
                **_secret_ring_kwargs()):
            return True
    return False

def _resolve_create_token(raw):
    """(token, refused, unverified) for a submitted token.

    A missing token keeps the old fail-open behavior for
    cached forms. A valid token passes. A token that
    already created a dataset still passes, so replays
    survive a password change. A genuinely issued but
    stale token creates without protection and is flagged
    unverified so the landing page can say the form was
    out of date. Anything else present but invalid or
    unsigned is logged without its value and counted per
    account; past the limit the caller refuses plainly
    instead of creating."""
    if not raw:
        return "", False, False
    valid = _valid_create_token(raw)
    if valid:
        return valid, False, False
    if store.create_token_claimed(
            current_app.config["DB_PATH"], session["user_id"], raw):
        return raw, False, False
    if _stale_legit_create_token(raw):
        current_app.logger.info(
            "event=stale_epoch_create_token user_id=%s",
            session["user_id"])
        return "", False, True
    count = store.record_invalid_create_token(
        current_app.config["DB_PATH"], session["user_id"])
    current_app.logger.warning(
        "event=invalid_create_token user_id=%s count=%s",
        session["user_id"], count)
    return "", count > store.INVALID_CREATE_TOKEN_LIMIT, True


def _template_draft(slug, variant="full"):
    tpl = checker.TEMPLATES.get(slug)
    if tpl is None:
        return None
    required = checker.template_required_columns(slug) or []
    return {
        "slug": slug,
        "name": tpl["name"],
        "vendor": tpl["vendor"],
        "source": tpl["source"],
        "summary": tpl["summary"],
        "columns": len(tpl["columns"]),
        "required_columns": len(required),
        "variant": variant,
        "variant_columns": (
            len(required) if variant == "required" else len(tpl["columns"])
        ),
        "has_custom_checks": bool(tpl.get("checks")),
    }

def _example_draft(slug):
    ex = checker.EXAMPLES.get(slug)
    if ex is None:
        return None
    return {
        "slug": slug,
        "name": ex["name"],
        "summary": ex["summary"],
        "columns": len(ex["columns"]),
    }

def _builder_error_target(error, prefill):
    """Field id an error-summary link should jump to.

    Keyboard users land on the summary after a failed save;
    the link must take them to the field that needs fixing,
    not leave them tabbing through the whole builder.
    """
    if not error:
        return None
    names = [str(col.get("name") or "")
             for col in (prefill or [])]
    match = re.search(r"Column '([^']+)' is listed twice",
                      error)
    if match:
        hits = [i for i, name in enumerate(names)
                if name == match.group(1)]
        if len(hits) > 1:
            return f"col-name-{hits[1] + 1}"
        if hits:
            return f"col-name-{hits[0] + 1}"
    match = re.match(r"([^:]{1,80}): ", error)
    if match and match.group(1) in names:
        return f"col-name-{names.index(match.group(1)) + 1}"
    if "at least one column" in error:
        return "add-col"
    if "template" in error.lower():
        return "template_pick"
    if "example" in error.lower():
        return "example_pick"
    if "Upload one" in error or "inferred a lot" in error:
        return "inference_file"
    if "name" in error.lower():
        return "dataset_name"
    # Unmapped errors get no field link: a confident link
    # to the wrong field is worse than none.
    return None


def _render_dataset_new(
    error=None,
    prefill=None,
    prefill_rules=None,
    prefill_lists=None,
    dataset_name="orders",
    draft=None,
    contract_origin="manual",
    inference_name="",
    inference_text="",
    template_slug="",
    template_variant="full",
    example_slug="",
    status=200,
    error_link=None,
    create_token=None,
):
    if template_variant not in checker.TEMPLATE_VARIANTS:
        template_variant = "full"
    columns = prefill or ORDERS_CONTRACT["columns"]
    return render_template(
        "dataset_new.html",
        error=error,
        error_link=error_link,
        error_target=_builder_error_target(error, columns),
        prefill=columns,
        prefill_rules=_rule_rows(prefill_rules),
        prefill_lists=_list_rows(prefill_lists),
        dataset_name=dataset_name,
        draft=draft,
        contract_origin=contract_origin,
        inference_name=inference_name,
        inference_text=inference_text,
        templates=checker.TEMPLATES,
        template_slug=template_slug,
        template_variant=template_variant,
        template_draft=_template_draft(template_slug, template_variant),
        examples=checker.EXAMPLES,
        example_slug=example_slug,
        example_draft=_example_draft(example_slug),
        create_token=create_token or _issue_create_token(),
    ), status

def dataset_infer():
    inference_name = request.form.get("inference_name", "").strip()
    inference_text = request.form.get("inference_text", "")
    uploaded = request.files.get("inference_file")
    has_upload = bool(uploaded and uploaded.filename)
    has_paste = bool(inference_text.strip())
    preserved_text = (
        inference_text if len(inference_text) <= 20_000 else ""
    )
    if has_upload == has_paste:
        return _render_dataset_new(
            error="Upload one CSV, XLSX, JSON, or NDJSON file, or paste CSV or JSON text.",
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=400,
        )
    if (
        len(store.list_datasets(current_app.config["DB_PATH"], session["user_id"]))
        >= store.MAX_DATASETS_PER_ACCOUNT
    ):
        return _render_dataset_new(
            error=(
                "Dataset limit reached "
                f"({store.MAX_DATASETS_PER_ACCOUNT} per account during "
                "beta). Delete a dataset you no longer need, then try "
                "again."
            ),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=400,
        )
    now = time.time()
    recent = [
        hit
        for hit in session.get("inference_times", [])
        if isinstance(hit, (int, float)) and hit > now - 3600
    ]
    if len(recent) >= current_app.config.get("INFERENCE_RATE_LIMIT", 20):
        return _render_dataset_new(
            error=(
                "You have inferred a lot of drafts this hour. "
                "Wait a while, then try again."
            ),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=429,
        )
    session["inference_times"] = recent + [now]
    try:
        if has_upload:
            contract, draft = onboarding.infer_from_upload(
                uploaded.filename,
                uploaded.read(),
                inference_name or None,
            )
        else:
            contract, draft = onboarding.infer_from_paste(
                inference_text,
                inference_name or None,
            )
    except engine.ValidationBusy as exc:
        return _render_dataset_new(
            error=str(exc),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=429,
        )
    except (ValueError, csv.Error) as exc:
        return _render_dataset_new(
            error=str(exc),
            inference_name=inference_name[:engine.MAX_NAME],
            inference_text=preserved_text,
            status=400,
        )
    _measurement_emit(
        "contract_draft_inferred",
        {
            "file_type": draft["file_type"],
            "row_bucket": events.rows_bucket(draft["rows"]),
            "column_count_bucket": events.columns_bucket(
                draft["columns"]
            ),
        },
    )
    return _render_dataset_new(
        prefill=contract["columns"],
        dataset_name=contract["name"],
        draft=draft,
        contract_origin="inferred",
    )

def dataset_new():
    if request.method == "GET":
        example_slug = request.args.get("example", "")
        if example_slug:
            contract = checker.example_contract(example_slug)
            if contract is None:
                return _render_dataset_new(
                    error="That example does not exist. Pick one from the list.",
                    status=400,
                )
            if (
                len(store.list_datasets(current_app.config["DB_PATH"], session["user_id"]))
                >= store.MAX_DATASETS_PER_ACCOUNT
            ):
                return _render_dataset_new(
                    error=(
                        "Dataset limit reached "
                        f"({store.MAX_DATASETS_PER_ACCOUNT} per account during "
                        "beta). Delete a dataset you no longer need, then try "
                        "again."
                    ),
                    status=400,
                )
            return _render_dataset_new(
                prefill=contract["columns"],
                prefill_rules=contract.get("cross_rules"),
                dataset_name=contract["name"],
                contract_origin="example",
                example_slug=example_slug,
            )
        slug = request.args.get("template", "")
        if not slug:
            return _render_dataset_new()
        variant = request.args.get("variant", "full")
        if variant not in checker.TEMPLATE_VARIANTS:
            return _render_dataset_new(
                error="Pick the full template or required columns only.",
                status=400,
            )
        contract = checker.template_contract(slug, variant)
        if contract is None:
            if slug in checker.TEMPLATES:
                # Required-only asked for a template whose vendor
                # requires no single column (Klaviyo).
                return _render_dataset_new(
                    error=(
                        "That template has no required-only contract: "
                        "the vendor requires no single column. Use the "
                        "full template and remove columns you do not "
                        "receive."
                    ),
                    status=400,
                )
            return _render_dataset_new(
                error="That template does not exist. Pick one from the list.",
                status=400,
            )
        if (
            len(store.list_datasets(current_app.config["DB_PATH"], session["user_id"]))
            >= store.MAX_DATASETS_PER_ACCOUNT
        ):
            return _render_dataset_new(
                error=(
                    "Dataset limit reached "
                    f"({store.MAX_DATASETS_PER_ACCOUNT} per account during "
                    "beta). Delete a dataset you no longer need, then try "
                    "again."
                ),
                status=400,
            )
        return _render_dataset_new(
            prefill=contract["columns"],
            dataset_name=contract["name"],
            contract_origin="template",
            template_slug=slug,
            template_variant=variant,
        )

    template_slug = request.form.get("template_slug", "")
    template_variant = request.form.get("template_variant", "full")
    example_slug = request.form.get("example_slug", "")
    if template_variant not in checker.TEMPLATE_VARIANTS:
        template_variant = "full"
    if (
        request.form.get("contract_origin") == "template"
        and template_slug in checker.TEMPLATES
    ):
        contract_origin = "template"
        example_slug = ""
    elif (
        request.form.get("contract_origin") == "example"
        and example_slug in checker.EXAMPLES
    ):
        contract_origin = "example"
        template_slug = ""
        template_variant = "full"
    elif request.form.get("contract_origin") == "inferred":
        contract_origin = "inferred"
        template_slug = ""
        template_variant = "full"
        example_slug = ""
    else:
        contract_origin = "manual"
        template_slug = ""
        template_variant = "full"
        example_slug = ""
    contract, error = _parse_contract_form(request.form)
    dataset_name = (
        request.form.get("dataset_name", "").strip()[:engine.MAX_NAME]
        or "orders"
    )
    if error:
        return _render_dataset_new(
            error=error,
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            create_token=request.form.get("create_token") or None,
        )

    if not contract["columns"]:
        return _render_dataset_new(
            error="A dataset needs at least one column.",
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            create_token=request.form.get("create_token") or None,
        )

    token, refused, unverified = _resolve_create_token(
        request.form.get("create_token", ""))
    if refused:
        return _render_dataset_new(
            error=(
                "This account has submitted too many "
                "forms that could not be verified, so "
                "this dataset was not created. Your "
                "entries are kept below. Wait 15 "
                "minutes, then submit this form again."
            ),
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            status=429,
        )
    try:
        dataset_id, create_state = store.create_dataset_once(
            current_app.config["DB_PATH"], session["user_id"], contract["name"],
            contract, token,
            secret=current_app.config["SECRET_KEY"],
            **_secret_ring_kwargs(),
        )
    except store.QuotaExceeded as exc:
        return _render_dataset_new(
            error=str(exc),
            prefill=contract["columns"],
            prefill_rules=contract.get("cross_rules"),
            prefill_lists=contract.get("expected_lists"),
            dataset_name=contract["name"],
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            create_token=request.form.get("create_token") or None,
            status=400,
        )
    if create_state in ("mismatch", "gone", "expired"):
        # Edited retry or deleted original: nothing was
        # created or changed. Show the edited values back
        # with a fresh token so creating a separate
        # dataset is an explicit submit, never automatic.
        if create_state == "mismatch":
            original = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
            error = (
                "This form was already submitted and "
                f"created \u201c{original['name']}\u201d. "
                "The changes in this retry were not saved. "
                "Open that dataset from your dashboard, or "
                "submit this form again to create a "
                "separate dataset with the values below."
            )
        elif create_state == "expired":
            error = (
                "This form was already submitted more "
                "than seven days ago, so it cannot be "
                "reused. Nothing was created. Check your "
                "dashboard for the dataset it created, or "
                "submit this form again to create a "
                "separate dataset with the values below."
            )
        else:
            error = (
                "This form created a dataset earlier, but "
                "that dataset has since been deleted, so "
                "nothing was restored. Submit this form "
                "again to create a new dataset with the "
                "values below, or leave this page to "
                "cancel."
            )
        error_link = None
        if create_state == "mismatch":
            original = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
            if original is not None:
                error_link = (
                    url_for("dataset_detail",
                            dataset_id=dataset_id),
                    f"Open \u201c{original['name']}\u201d",
                )
        return _render_dataset_new(
            error=error,
            error_link=error_link,
            prefill=_builder_prefill(request.form),
            prefill_rules=_builder_rule_prefill(request.form),
            prefill_lists=_builder_list_prefill(request.form),
            dataset_name=dataset_name,
            contract_origin=contract_origin,
            template_slug=template_slug,
            template_variant=template_variant,
            example_slug=example_slug,
            status=409,
        )
    session["builder_saved_draft"] = (
        "datawatch-builder-draft:"
        + session["username"] + ":/datasets/new")
    if create_state == "replay":
        return redirect(url_for(
            "dataset_detail", dataset_id=dataset_id,
            notice="already-created"))
    if unverified:
        return redirect(url_for(
            "dataset_detail", dataset_id=dataset_id,
            notice="unverified-form"))
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id))

def dataset_detail(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    alert_prefill = None
    if request.args.get("suggest") == "1" and not dataset.get("is_sample"):
        suggestion = suggestions.threshold_suggestions(
            store.recent_deliveries(
                current_app.config["DB_PATH"], dataset_id, limit=suggestions.WINDOW
            )
        )
        if suggestion["enough"]:
            alert_prefill = {
                "score_below": suggestion["score_below"],
                "errors_above": suggestion["errors_above"],
            }
    notice = None
    replay_verbs = {
        "already-created": "Already saved",
        "already-imported": "Already imported",
        "already-cloned": "Already cloned",
    }
    replay_verb = replay_verbs.get(request.args.get("notice"))
    if replay_verb:
        notice = (
            f"{replay_verb}. Your earlier submit created "
            f"\u201c{dataset['name']}\u201d, so no duplicate "
            "was made and you are viewing that saved "
            "dataset. Any changes typed after that first "
            "save were not applied. Need a separate copy? "
            "Clone this dataset below or start a new one "
            "from the dashboard."
        )
    if request.args.get("notice") == "unverified-form":
        notice = (
            "Saved. The form you submitted was out of "
            "date, so it could not be checked for a "
            "duplicate submit. If you meant to retry an "
            "earlier save, check your dashboard for a "
            "copy before creating another. Reloading "
            "the form before the next create avoids "
            "this."
        )
    if request.args.get("notice") == "unchanged":
        notice = (
            "Nothing changed: the contract checks exactly "
            "what the current version checks, so no new "
            "version was saved and explicit defaults were "
            "not pinned. This save does not reactivate "
            "warning acknowledgements."
        )
    return _render_dataset(
        dataset, alert_prefill=alert_prefill, notice=notice
    )

def dataset_tags_add(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    raw = request.form.get("tags", "")
    _tags, error = store.add_dataset_tags(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], raw.split(",")
    )
    if error:
        return _render_dataset(dataset, error), 400
    return redirect(url_for("dataset_detail", dataset_id=dataset_id) + "#tags")

def dataset_tags_remove(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    store.remove_dataset_tag(
        current_app.config["DB_PATH"], dataset_id, session["user_id"], request.form.get("tag", "")
    )
    return redirect(url_for("dataset_detail", dataset_id=dataset_id) + "#tags")

def dataset_run(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)

    text = None
    xlsx_bytes = None
    json_bytes = None
    filename = None
    source_encoding = None

    sample = request.form.get("sample")
    if sample in ("clean", "dirty"):
        sample_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "data",
            f"sample_orders_{sample}.csv",
        )
        with open(sample_path, encoding="utf-8") as f:
            text = f.read()
        filename = os.path.basename(sample_path)
    elif request.files.get("csv_file") and request.files["csv_file"].filename:
        uploaded = request.files["csv_file"]
        data = uploaded.read()
        filename = uploaded.filename
        # Content decides; a .xlsx/.json name whose content is not
        # that format is refused instead of being decoded as
        # mangled CSV text.
        if engine.is_xlsx_bytes(data):
            xlsx_bytes = data
        elif filename.lower().endswith(".xlsx"):
            return _render_dataset(
                dataset, "That file is not a valid XLSX workbook."
            )
        elif filename.lower().endswith(".csv"):
            try:
                text, source_encoding = engine.decode_text_bytes(data)
            except ValueError as exc:
                return _render_dataset(dataset, str(exc))
        elif engine.sniff_json_kind(data) is not None:
            json_bytes = data
        elif filename.lower().endswith((".json", ".ndjson")):
            return _render_dataset(
                dataset,
                "That file is not valid JSON. Upload a JSON array "
                "of objects or NDJSON (one object per line).",
            )
        else:
            try:
                text, source_encoding = engine.decode_text_bytes(data)
            except ValueError as exc:
                return _render_dataset(dataset, str(exc))
    elif request.form.get("csv_text"):
        pasted = request.form["csv_text"]
        if engine.sniff_json_kind(pasted.encode("utf-8")) is not None:
            json_bytes = pasted.encode("utf-8")
            filename = "pasted.json"
        else:
            text = pasted
            filename = "pasted.csv"

    if text is None and xlsx_bytes is None and json_bytes is None:
        return _render_dataset(
            dataset,
            "Upload a CSV, XLSX, JSON, or NDJSON file, paste CSV "
            "or JSON text, or use a sample.",
        )

    try:
        run_id, _result = monitor.execute_run(
            current_app.config["DB_PATH"], dataset, text, filename, require_data_rows=True,
            xlsx_bytes=xlsx_bytes, json_bytes=json_bytes,
            source_encoding=source_encoding,
        )
    except engine.ValidationBusy as exc:
        return _render_dataset(dataset, str(exc)), 429
    except (ValueError, csv.Error) as exc:
        return _render_dataset(dataset, str(exc))
    return redirect(url_for("run_detail", run_id=run_id))

VALID_INTERVALS = (15, 60, 360, 1440)

def dataset_schedule(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        interval = int(request.form.get("interval_minutes", "").strip())
    except ValueError:
        interval = None
    if interval not in VALID_INTERVALS:
        return _render_dataset(dataset, "Pick a valid interval.")
    enabled = request.form.get("enabled") == "on"
    store.upsert_schedule(current_app.config["DB_PATH"], dataset_id, interval, enabled)
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))

def dataset_run_now(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    stored = store.get_last_csv(current_app.config["DB_PATH"], dataset_id)
    if stored is None:
        return _render_dataset(
            dataset,
            "Upload or run a file first — there is nothing to re-check yet.",
        )
    try:
        run_id, _result = monitor.execute_run(
            current_app.config["DB_PATH"], dataset, stored["text"], stored["filename"],
            source="scheduled",
        )
    except engine.ValidationBusy as exc:
        return _render_dataset(dataset, str(exc)), 429
    except (ValueError, csv.Error) as e:
        return _render_dataset(dataset, str(e))
    return redirect(url_for("run_detail", run_id=run_id))

def dataset_alert_rules(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    score_raw = (request.form.get("score_below") or "").strip()
    errors_raw = (request.form.get("errors_above") or "").strip()
    warnings_raw = (request.form.get("warnings_above") or "").strip()

    score_below = None
    if score_raw:
        try:
            score_below = float(score_raw)
        except ValueError:
            score_below = None
            return _render_dataset(
                dataset, "Score threshold must be a number between 0 and 100."
            )
        if not 0 <= score_below <= 100:
            return _render_dataset(
                dataset, "Score threshold must be a number between 0 and 100."
            )

    errors_above = None
    if errors_raw:
        try:
            errors_above = int(errors_raw)
        except ValueError:
            return _render_dataset(
                dataset,
                "Error threshold must be a whole number of 0 or more.",
            )
        if errors_above < 0:
            return _render_dataset(
                dataset,
                "Error threshold must be a whole number of 0 or more.",
            )

    warnings_above = None
    if warnings_raw:
        try:
            warnings_above = int(warnings_raw)
        except ValueError:
            return _render_dataset(
                dataset,
                "Warning threshold must be a whole number of 0 or more.",
            )
        if warnings_above < 0:
            return _render_dataset(
                dataset,
                "Warning threshold must be a whole number of 0 or more.",
            )

    store.set_alert_rules(
        current_app.config["DB_PATH"], dataset_id, score_below, errors_above, warnings_above
    )
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))

def dataset_add_allowed_value(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    try:
        run_id = int(request.form.get("run_id", ""))
    except ValueError:
        run_id = None
    _version, error = store.add_allowed_value(
        current_app.config["DB_PATH"],
        dataset_id,
        session["user_id"],
        request.form.get("column", ""),
        request.form.get("value", ""),
        run_id=run_id,
    )
    if error:
        return _render_dataset(dataset, error), 400
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id) + "#warning-values"
    )

# Registered here, where these routes originally sat, so


def register(app):
    # Registered where these routes originally sat in create_app,
    # so rule order is preserved exactly.
    app.add_url_rule("/datasets/new/infer", endpoint="dataset_infer",
                     view_func=login_required(dataset_infer),
                     methods=["POST"])
    app.add_url_rule("/datasets/new", endpoint="dataset_new",
                     view_func=login_required(dataset_new),
                     methods=["GET", "POST"])
    app.add_url_rule("/datasets/<int:dataset_id>",
                     endpoint="dataset_detail",
                     view_func=login_required(dataset_detail),
                     methods=["GET"])
    app.add_url_rule("/datasets/<int:dataset_id>/tags",
                     endpoint="dataset_tags_add",
                     view_func=login_required(dataset_tags_add),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/tags/remove",
                     endpoint="dataset_tags_remove",
                     view_func=login_required(dataset_tags_remove),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/run",
                     endpoint="dataset_run",
                     view_func=login_required(dataset_run),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/schedule",
                     endpoint="dataset_schedule",
                     view_func=login_required(dataset_schedule),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/run-now",
                     endpoint="dataset_run_now",
                     view_func=login_required(dataset_run_now),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/alert-rules",
                     endpoint="dataset_alert_rules",
                     view_func=login_required(dataset_alert_rules),
                     methods=["POST"])
    app.add_url_rule("/datasets/<int:dataset_id>/allowed-values",
                     endpoint="dataset_add_allowed_value",
                     view_func=login_required(
                         dataset_add_allowed_value),
                     methods=["POST"])
