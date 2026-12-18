"""Account page and API key views (track KC).

Extracted verbatim from ingest_account.py. ingest_account
re-exports every name here and registers the views on the
recurring blueprint in the original position, so endpoint
names, URLs, and methods are unchanged. This module is
canonical for patching MAX_ACTIVE_KEYS and the account views;
it never imports ingest_account or recurring.
"""

import secrets

from flask import (
    Response,
    abort,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import mailer
import store
from recurring_helpers import _db, _login_required, _no_store

MAX_ACTIVE_KEYS = 10


def render_account_page(new_key=None, error=None, message=None, status=200):
    """The one account page: identity, usage, API keys, password, export,
    delete. trust.py renders through here too, so every path supplies the
    full template context and the no-store headers."""
    user_id = session["user_id"]
    import pilot as _pilot
    receipt = _pilot.beta_acceptance_receipt(
        _db(), user_id, session.get("username"))
    resp = Response(
        render_template(
            "account.html",
            user=store.get_user_by_id(_db(), user_id),
            workspace=store.get_personal_workspace(_db(), user_id),
            usage=store.usage_counts(_db(), user_id),
            keys=store.list_api_keys(_db(), user_id),
            new_key=new_key,
            error=error,
            message=message,
            max_keys=MAX_ACTIVE_KEYS,
            mail_enabled=mailer.is_enabled(),
            beta_receipt=receipt,
        ),
        status=status,
    )
    return _no_store(resp)


_account_page = render_account_page


@_login_required
def account():
    return _account_page()


@_login_required
def create_api_key():
    name = (request.form.get("name") or "").strip()
    if not name or len(name) > 60:
        return _account_page(
            error="Give the key a name of 1 to 60 characters.", status=400
        )
    raw_key = "dw_live_" + secrets.token_urlsafe(32)
    if (
        store.create_api_key(_db(), session["user_id"], name, raw_key, MAX_ACTIVE_KEYS)
        is None
    ):
        return _account_page(
            error=f"You already have {MAX_ACTIVE_KEYS} active keys. Revoke one first.",
            status=400,
        )
    return _account_page(new_key={"name": name, "value": raw_key})


@_login_required
def revoke_api_key(key_id):
    if not store.revoke_api_key(_db(), key_id, session["user_id"]):
        abort(404)
    return redirect(url_for("recurring.account"))
