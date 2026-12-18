"""Webhook signing secret routes (track II).

Extracted verbatim from recurring.py: step-up password confirmation
plus generate/rotate, end-overlap, and revoke for per-dataset
webhook signing secrets. Patch target for the moved names
(including webhook_signing_limiter) is this module,
webhook_signing_routes; recurring re-exports them identically and
registers the routes in their original position.
"""

import hashlib
import os
import secrets
import sqlite3
import threading

from flask import (
    Response,
    abort,
    current_app,
    g,
    make_response,
    redirect,
    request,
    session,
    url_for,
)

import auth
import edge
import store
from recurring_helpers import (
    KeyRateLimiter,
    _db,
    _login_required,
    _no_store,
    _owned_dataset,
)
from recurring_settings import _dataset_page_with_error


# Signing secret generation is owner-triggered; cap it so
# a stuck client cannot rotate in a loop and break the
# receiver (track DA).
webhook_signing_limiter = KeyRateLimiter(limit=10, window=3600)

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


@_login_required
def webhook_signing_generate(dataset_id):
    _owned_dataset(dataset_id)
    if not os.environ.get("DATAWATCH_SECRET"):
        # A persistent secret encrypted under a
        # per-process key would break on restart;
        # refuse instead of minting a doomed secret.
        return _dataset_page_with_error(
            dataset_id,
            "Webhook signing needs the server secret "
            "configured first. Deliveries stay unsigned "
            "until then.", 503)
    try:
        overlap_seconds = int(
            request.form.get("overlap_seconds", "0"))
    except ValueError:
        overlap_seconds = -1
    if overlap_seconds not in store.SIGNING_OVERLAP_CHOICES:
        return _dataset_page_with_error(
            dataset_id,
            "Choose an overlap window of none, "
            "1 hour, 24 hours, or 7 days. "
            "Nothing was changed.", 400)
    # Keep the chosen window selected if step-up
    # refuses, so a retry cannot silently widen a
    # no-overlap rotation into 24 hours (track DC
    # review).
    g.webhook_overlap_choice = overlap_seconds
    existing = store.webhook_signing_status(
        _db(), dataset_id)
    if existing is not None:
        # Rotation is a step-up action (track DC);
        # first generation has no receiver trust to
        # break and stays one click.
        refused = _signing_step_up(
            dataset_id, "webhook_signing_rotate")
        if refused is not None:
            return refused
    if webhook_signing_limiter.hit(dataset_id):
        return _dataset_page_with_error(
            dataset_id,
            "Too many signing secret changes for this "
            "dataset. Try again later.", 429)
    if (existing is not None and overlap_seconds
            and not existing["usable"]):
        # The old secret cannot sign, so no overlap
        # starts; say so beside the new secret.
        g.webhook_overlap_unusable = True
    raw = "whsec_" + secrets.token_urlsafe(32)
    try:
        store.set_webhook_signing_secret(
            _db(), dataset_id, raw,
            actor_user_id=session["user_id"],
            overlap_seconds=overlap_seconds,
            expected_fingerprint=(
                existing["fingerprint"]
                if existing else None))
    except store.SigningStateChanged:
        return _dataset_page_with_error(
            dataset_id,
            "The signing secret changed while you "
            "were confirming, so nothing was "
            "changed. Reload this page and check "
            "the current fingerprint before "
            "trying again.", 409)
    g.webhook_signing_secret = raw
    resp = current_app.view_functions["dataset_detail"](
        dataset_id=dataset_id)
    if not isinstance(resp, Response):
        resp = Response(resp)
    return _no_store(resp)


@_login_required
def webhook_signing_end_overlap(dataset_id):
    _owned_dataset(dataset_id)
    status = store.webhook_signing_status(
        _db(), dataset_id)
    if status is not None and status["overlap_active"]:
        refused = _signing_step_up(
            dataset_id, "webhook_signing_end_overlap")
        if refused is not None:
            return refused
        try:
            store.end_webhook_signing_overlap(
                _db(), dataset_id,
                actor_user_id=session["user_id"],
                expected_overlap_until=(
                    status["overlap_until"]))
        except store.SigningStateChanged:
            return _dataset_page_with_error(
                dataset_id,
                "The signing secret changed while "
                "you were confirming, so nothing "
                "was changed. Reload this page and "
                "check the overlap before trying "
                "again.", 409)
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#recurring")


@_login_required
def webhook_signing_revoke(dataset_id):
    _owned_dataset(dataset_id)
    existing = store.webhook_signing_status(
        _db(), dataset_id)
    if existing is not None:
        refused = _signing_step_up(
            dataset_id, "webhook_signing_revoke")
        if refused is not None:
            return refused
    try:
        store.revoke_webhook_signing_secret(
            _db(), dataset_id,
            actor_user_id=session["user_id"],
            expected_fingerprint=(
                existing["fingerprint"]
                if existing else None))
    except store.SigningStateChanged:
        return _dataset_page_with_error(
            dataset_id,
            "The signing secret changed while you "
            "were confirming, so nothing was "
            "revoked. Reload this page and check "
            "the current fingerprint before "
            "trying again.", 409)
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#recurring")


def register(bp):
    bp.add_url_rule(
        "/datasets/<int:dataset_id>/webhook-signing",
        endpoint="webhook_signing_generate",
        view_func=webhook_signing_generate, methods=["POST"])
    bp.add_url_rule(
        "/datasets/<int:dataset_id>/webhook-signing/end-overlap",
        endpoint="webhook_signing_end_overlap",
        view_func=webhook_signing_end_overlap, methods=["POST"])
    bp.add_url_rule(
        "/datasets/<int:dataset_id>/webhook-signing/revoke",
        endpoint="webhook_signing_revoke",
        view_func=webhook_signing_revoke, methods=["POST"])
