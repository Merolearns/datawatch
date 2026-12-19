"""Webhook signing secret routes (track II).

Extracted verbatim from recurring.py: step-up password confirmation
plus generate/rotate, end-overlap, and revoke for per-dataset
webhook signing secrets. Patch target for the moved names
(including webhook_signing_limiter) is this module,
webhook_signing_routes; recurring re-exports them identically and
registers the routes in their original position. The step-up
confirmation itself moved to webhook_signing_step_up (track LA);
patch that module for SIGNING_STEP_UP_POOL and _signing_step_up.
"""

import os
import secrets

from flask import (
    Response,
    current_app,
    g,
    redirect,
    request,
    session,
    url_for,
)

import store
from recurring_helpers import (
    KeyRateLimiter,
    _db,
    _login_required,
    _no_store,
    _owned_dataset,
)
from recurring_settings import _dataset_page_with_error
from webhook_signing_step_up import (  # noqa: F401  (re-exported; patch webhook_signing_step_up)
    SIGNING_STEP_UP_POOL,
    _signing_step_up,
)


# Signing secret generation is owner-triggered; cap it so
# a stuck client cannot rotate in a loop and break the
# receiver (track DA).
webhook_signing_limiter = KeyRateLimiter(limit=10, window=3600)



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
