"""Webhook signing step-up confirmation (track LA).

Extracted verbatim from webhook_signing_routes.py: the
step-up password confirmation that guards signing secret
rotation, end-overlap, and revoke, in its own re-auth
limiter pool. Patch target for the moved names is this
module, webhook_signing_step_up; webhook_signing_routes
re-exports them identically and its views call the
re-exported names.
"""

import hashlib
import sqlite3
import threading

from flask import abort, make_response, request, session

import auth
import edge
import store
from recurring_helpers import _db
from recurring_settings import _dataset_page_with_error


# Step-up pool for signing changes (track DC): the ops
# re-auth limiter machinery with its own pool, so a
# stolen session alone cannot rotate or revoke a
# signing secret, and signing failures never lock
# admin ops actions.
SIGNING_STEP_UP_POOL = "webhook_signing"


def _signing_step_up(dataset_id, action):
    """Confirm the account password before a signing
    change. Returns None when confirmed, else the
    dataset page with a plain refusal. Reserve before
    verify, heartbeat the lease, confirm failures,
    clear on success: the ops pattern (tracks BY, CA,
    CC, CE) in the signing pool."""
    user = store.get_user_by_id(_db(), session["user_id"])
    if user is None:
        abort(404)
    ip_key = hashlib.sha256(
        ("signing-ip:" + edge.client_ip()).encode(
            "utf-8")).hexdigest()
    pool = SIGNING_STEP_UP_POOL
    # Revoke is exempt from the pool-wide cap (track
    # DC review): a handful of accounts must not lock
    # everyone out of revoking a compromised secret.
    # Per-account and per-address caps still bound
    # password guessing.
    global_cap = action != "webhook_signing_revoke"

    def refuse(message, status, retry_after=None):
        page, _status = _dataset_page_with_error(
            dataset_id, message, status)
        response = make_response(page, status)
        response.headers["Cache-Control"] = "no-store"
        if retry_after:
            response.headers["Retry-After"] = retry_after
        return response

    spray_scope, spray_unlock = \
        store.ops_reauth_spray_locked(
            _db(), ip_key, pool=pool,
            global_cap=global_cap)
    if spray_scope:
        store.audit_ops_reauth_spray_lock(
            _db(), user["id"], action, spray_scope,
            pool=pool, dataset_id=dataset_id)
        where = (
            "from this network address"
            if spray_scope == "ip" else
            "across all accounts")
        return refuse(
            "Too many failed password checks " + where
            + ". Password confirmation for signing "
            "changes is locked until "
            + (spray_unlock
               or "15 minutes from the first failure")
            + "; attempts during the lock do not "
            "extend it. The limit is shared across "
            "signing changes. Your session and signing "
            "in are not affected. Nothing was changed; "
            "check your choices below before "
            "resubmitting once the lock ends.",
            429, retry_after="900")
    if store.ops_reauth_locked(
            _db(), user["id"], pool=pool):
        _count, unlock = \
            store.ops_reauth_failures_in_window(
                _db(), user["id"], pool=pool)
        return refuse(
            "Too many failed or interrupted password "
            "checks. Password confirmation for signing "
            "changes is locked until "
            + (unlock
               or "15 minutes from the first failure")
            + "; attempts during the lock do not "
            "extend it. The limit is shared across "
            "signing changes. Your session and signing "
            "in are not affected. Nothing was changed; "
            "check your choices below before "
            "resubmitting once the lock ends.",
            429, retry_after="900")
    reserved = store.record_ops_reauth_failure(
        _db(), user["id"], ip_key=ip_key, reserve=True,
        pool=pool, global_cap=global_cap)
    if reserved is None:
        spray_scope, _unlock = \
            store.ops_reauth_spray_locked(
                _db(), ip_key, pool=pool,
                global_cap=global_cap)
        if not spray_scope and not \
                store.ops_reauth_locked(
                    _db(), user["id"], pool=pool):
            store.audit_ops_reauth_inflight_refusal(
                _db(), user["id"], action, pool=pool,
                dataset_id=dataset_id)
            scope = store.ops_reauth_inflight_scope(
                _db(), user["id"], ip_key, pool=pool)
            where = {
                "admin": "for your account",
                "ip": "from this network address",
                "global": "across all accounts",
            }.get(scope, "")
            return refuse(
                "Too many password checks are already "
                "in flight"
                + (f" {where}" if where else "")
                + ". This is not a lockout and does "
                "not count toward your password-failure "
                "limit: checks that stop responding "
                "release their slot within 30 seconds. "
                "Nothing was changed; wait half a "
                "minute and resubmit. Your session and "
                "signing in are not affected.",
                429, retry_after="30")
        return refuse(
            "Too many failed or interrupted password "
            "checks. Password confirmation for signing "
            "changes is locked for up to 15 minutes; "
            "attempts during the lock do not extend "
            "it. Your session and signing in are not "
            "affected. Nothing was changed.",
            429, retry_after="900")
    heartbeat_stop = threading.Event()

    def _heartbeat():
        while not heartbeat_stop.wait(10):
            try:
                extended = store.\
                    heartbeat_ops_reauth_reservation(
                        _db(), reserved)
            except sqlite3.Error:
                continue
            if not extended:
                break

    heartbeat_thread = threading.Thread(
        target=_heartbeat, daemon=True)
    heartbeat_thread.start()
    try:
        password_ok = auth.verify_password(
            request.form.get("password", ""),
            user["password_hash"])
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5)
    if not password_ok:
        store.confirm_ops_reauth_failure(
            _db(), reserved, user_id=user["id"],
            ip_key=ip_key, pool=pool)
        store.audit_ops_reauth_failure(
            _db(), user["id"], action, pool=pool,
            dataset_id=dataset_id)
        failures, _unlock = \
            store.ops_reauth_failures_in_window(
                _db(), user["id"], pool=pool)
        left = max(0, store.OPS_REAUTH_LIMIT - failures)
        return refuse(
            "That password did not match, so nothing "
            "was changed. Check your choices below; "
            "only the password needs typing again. "
            + (f"{left} attempt"
               + ("s" if left != 1 else "")
               + " left before a 15-minute lock."
               if left else
               "That was the last attempt; password "
               "confirmation is now locked for "
               "15 minutes."),
            403)
    store.release_ops_reauth_attempt(_db(), reserved)
    store.reset_ops_reauth_failures(
        _db(), user["id"], before_row_id=reserved,
        pool=pool)
    return None
