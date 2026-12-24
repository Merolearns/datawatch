"""Contract import/export routes (track KS).

Extracted verbatim from dashboard_routes.py with no behavior
change: same URLs, methods, and endpoint names (registration
stays in dashboard_routes.register_dashboard). Patch target
for leaf-internal calls is this module, contract_io_routes;
dashboard_routes and app re-export the moved names
identically. Contract import parsing lives in
contract_import_parse.py (track OF) and is re-exported
below; patch that module for the parsing helpers.
"""

import json
import re

from flask import (
    Response,
    abort,
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import builder_routes
import checker
import dashboard_home_routes
import route_helpers
import store

_CONTRACT_COLUMN_KEYS = builder_routes._CONTRACT_COLUMN_KEYS
_keep_contract_key = builder_routes._keep_contract_key
CONTRACT_EXPORT_FORMAT = builder_routes.CONTRACT_EXPORT_FORMAT
CONTRACT_IMPORT_MAX_BYTES = builder_routes.CONTRACT_IMPORT_MAX_BYTES
_render_dashboard = dashboard_home_routes._render_dashboard

from contract_import_parse import (  # noqa: F401  (re-exported)
    _parse_contract_import,
    _sanitize_contract_name,
)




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
