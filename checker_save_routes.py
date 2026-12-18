"""Save-as-contract route group (track JT).

Extracted from checker_routes.py: the shared checker form page,
pending-contract claim, dataset creation from a checked contract,
and the POST /check/save route. checker_routes registers the
route on its blueprint in its original position and re-exports
every name here, so existing callers are unchanged.
checker_save_routes is canonical for patching these helpers;
rebinding them on checker_routes does not affect leaf-internal
calls. Importing this module alone registers nothing;
checker_routes is the registration entry point. Checker core
helpers are read through the checker module at call time (lazy
import), so patching checker.sanitize_contract and friends keeps
working and either module can be imported first.
"""

import json
import secrets
import time

from flask import (
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import store


def claim_pending_contract(db_path, user_id):
    """After login/register: turn a pending contract into a dataset.
    Returns the dataset URL, or None when there is nothing pending.

    The session cookie carries only a random token; the contract waits in
    the database, is deleted on claim, and is ignored once expired."""
    import checker as _core  # lazy: avoids the import cycle
    token = session.pop("pending_contract_token", None)
    if not isinstance(token, str):
        return None
    contract = _core.sanitize_contract(
        store.take_pending_contract(db_path, token, time.time())
    )
    if contract is None:
        return None
    try:
        return _create_dataset(db_path, user_id, contract)
    except store.QuotaExceeded:
        # At the dataset quota the pending contract cannot be saved.
        # Login still succeeds; the user frees a dataset and re-checks.
        return None


def _create_dataset(db_path, user_id, contract):
    dataset_id = store.create_dataset(db_path, user_id, contract["name"], contract)
    return url_for("dataset_detail", dataset_id=dataset_id)


def _form_page(template_name, slug=None, error=None, status=200):
    import checker as _core  # lazy: avoids the import cycle
    tpl = _core.TEMPLATES.get(slug)
    ex = _core.EXAMPLES.get(slug)
    required_contract = _core.template_contract(slug, "required") if tpl else None
    return render_template(
        template_name,
        templates=_core.TEMPLATES,
        examples=_core.EXAMPLES,
        slug=slug,
        tpl=tpl,
        ex=ex,
        error=error,
        max_rows=_core.MAX_ROWS,
        save_json=(
            json.dumps(_core._compact(_core.template_contract(slug)))
            if tpl
            else json.dumps(_core._compact(_core.example_contract(slug)))
            if ex
            else None
        ),
        save_required_json=(
            json.dumps(_core._compact(required_contract)) if required_contract else None
        ),
        template_total_columns=len(tpl["columns"]) if tpl else 0,
        template_required_columns=(
            len(required_contract["columns"]) if required_contract else 0
        ),
    ), status


def save():
    import checker as _core  # lazy: avoids the import cycle
    # The checked contract comes back in the form, not the session cookie, so
    # a 100-column contract cannot overflow the cookie. It is untrusted input:
    # sanitize_contract keeps whitelisted keys, types, and patterns only.
    raw = request.form.get("contract", "")
    try:
        contract = (
            _core.sanitize_contract(json.loads(raw)) if len(raw) <= _core.SAVE_FIELD_MAX else None
        )
    except (ValueError, RecursionError):  # bad or deeply nested JSON
        contract = None
    form_slug = request.form.get("template", "")
    if contract is None and form_slug not in _core.EXAMPLES:
        # Example saves rebuild server-side below and never read the
        # hidden field, so a missing or garbled field cannot block them.
        return redirect(url_for("checker.check"))
    form_variant = request.form.get("template_variant", "")
    if form_slug in _core.EXAMPLES:
        # Example-page save: rebuild the full example contract
        # server-side, whatever the hidden form field carried.
        contract = _core.example_contract(form_slug)
        session.pop("measurement_template_variant", None)
    elif form_slug in _core.TEMPLATES and form_variant in _core.TEMPLATE_VARIANTS:
        # Template-page save: rebuild the chosen variant server-side so
        # the saved contract always matches the disclosed column count,
        # whatever the hidden form field carried.
        variant_contract = _core.template_contract(form_slug, form_variant)
        if variant_contract is None:
            return _form_page(
                "check.html",
                form_slug,
                "That template has no required-only contract. "
                "Save the full template, or trim it in the builder.",
                400,
            )
        contract = variant_contract
        session["measurement_template_variant"] = form_variant
    else:
        session.pop("measurement_template_variant", None)
    if _core._entry(form_slug) is not None or form_slug == "inferred":
        session["measurement_last_slug"] = form_slug
        session["measurement_template_slug"] = form_slug
    db_path = current_app.config["DB_PATH"]
    if session.get("user_id"):
        try:
            return redirect(_create_dataset(db_path, session["user_id"], contract))
        except store.QuotaExceeded as exc:
            return _form_page("check.html", error=str(exc), status=400)
    old = session.pop("pending_contract_token", None)
    if isinstance(old, str):
        store.take_pending_contract(db_path, old, time.time())
    token = secrets.token_urlsafe(32)
    now = time.time()
    if not store.add_pending_contract(
        db_path, token, _core._compact(contract), now + _core.PENDING_TTL, now, _core.PENDING_MAX_LIVE
    ):
        return _form_page(
            "check.html",
            error="Too many contracts are waiting to be saved right now. "
            "Create an account first, then check and save the file again.",
            status=429,
        )
    session["pending_contract_token"] = token
    return redirect(url_for("register"))


def register(bp):
    bp.add_url_rule("/check/save", view_func=save, methods=["POST"])
