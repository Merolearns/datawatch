"""Public share links for runs (track GG).

Extracted verbatim from recurring.py: create and revoke share
links, the public share page, and its CSV downloads. Share
tokens are shown once and stored only as SHA-256 hashes.
recurring re-exports every name here and registers these views
on its blueprint in the original position, so endpoint names
(recurring.share_page and friends) and URLs are unchanged.
share_links is canonical for patching these functions. The
public access helpers (_public, _shared_run, _unavailable)
live in share_access (track OW) and are re-exported here;
share_access is canonical for patching them. The CSV download
machinery (_csv_download, split_rows, share_download) lives in
share_downloads (track PQ) and is re-exported here;
share_downloads is canonical for patching it.
"""

import datetime
import secrets
from urllib.parse import urlsplit

from flask import (
    Response,
    abort,
    current_app,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import checker
import engine
import monitor
import print_identity
import store
from recurring_helpers import (
    _db,
    _login_required,
    _no_store,
    _now,
    _owned_run,
)
from share_access import (  # noqa: F401  (re-exported)
    _public,
    _shared_run,
    _unavailable,
)
from share_downloads import (  # noqa: F401  (re-exported)
    _csv_download,
    share_download,
    split_rows,
)

SHARE_VIOLATION_LIMIT = 200
SHARE_EXPIRY_DAYS = (1, 7, 30, 90)


def _share_origin():
    """Origin for share URLs, never from an untrusted Host header.

    A spoofed Host would otherwise put an attacker domain into
    the printed share link and QR code, leaking the bearer token
    to whoever scans it. Loopback stays local for development;
    everything else goes through the allowlisted public base.
    """
    origin = monitor.public_origin()
    if origin:
        return origin
    local = urlsplit(request.host_url).hostname in {
        "localhost", "127.0.0.1", "::1"}
    if local:
        return request.scheme + "://" + request.host
    return checker.public_base()

@_login_required
def create_share(run_id):
    _owned_run(run_id)
    try:
        days = int(request.form.get("expires_days", ""))
    except ValueError:
        days = None
    if days not in SHARE_EXPIRY_DAYS:
        g.share_error = "Pick an expiry of 1, 7, 30, or 90 days."
        return current_app.view_functions["run_detail"](run_id=run_id), 400
    origin = _share_origin()
    token = secrets.token_urlsafe(32)
    expires_at = (_now() + datetime.timedelta(days=days)).isoformat()
    store.create_share_link(_db(), run_id, token, expires_at)
    share_url = origin + url_for("recurring.share_page", token=token)
    page = current_app.view_functions["run_detail"](run_id=run_id, new_share_url=share_url)
    return _no_store(Response(page))


@_login_required
def revoke_share(run_id, link_id):
    if not store.revoke_share_link(_db(), link_id, run_id, session["user_id"]):
        abort(404)
    # Land keyboard users back on the share section, not at
    # the top of the page, after the Revoke button disappears.
    return redirect(url_for("run_detail", run_id=run_id)
                    + "#share-heading")


def share_page(token):
    link, run = _shared_run(token)
    if run is None:
        return _unavailable(invalid_token=True)
    store.record_share_open(_db(), link["id"])
    dataset = store.get_dataset(_db(), run["dataset_id"])
    grouped_errors = [
        ((group["column"] or "", group["rule"]), group["count"])
        for group in run["violations_summary"]
        if group.get("severity") != "warning"
    ]
    grouped_warnings = [
        ((group["column"] or "", group["rule"]), group["count"])
        for group in run["violations_summary"]
        if group.get("severity") == "warning"
        and not group.get("acknowledged")
    ]
    grouped_acknowledged = [
        (
            (
                group["column"] or "",
                group["rule"],
                (
                    f"{group['group_by']} {group['group']!r}"
                    if group.get("group") is not None
                    else "whole rule"
                ),
            ),
            group["count"],
        )
        for group in run["violations_summary"]
        if group.get("severity") == "warning"
        and group.get("acknowledged")
    ]
    share_url = _share_origin() + url_for(
        "recurring.share_page", token=token)
    try:
        qr_svg = print_identity.qr_svg(
            share_url, "QR code for this share link")
    except ValueError:
        qr_svg = None
    share_violations = run["violations"][:SHARE_VIOLATION_LIMIT]
    previous = store.previous_run_summary(_db(), run["dataset_id"], run["id"])
    return _public(
        render_template(
            "share.html",
            token=token,
            link=link,
            run=run,
            diff=engine.run_diff(run, previous),
            dataset_name=dataset["name"] if dataset else "Dataset",
            verification_code=print_identity.verification_code(
                run["id"], run["score"], dataset["name"]
                if dataset else "Dataset",
                run.get("contract_version_no"), run["created_at"]),
            share_url=share_url,
            qr_svg=qr_svg,
            grouped_errors=grouped_errors,
            grouped_warnings=grouped_warnings,
            grouped_acknowledged=grouped_acknowledged,
            violations=[
                v for v in share_violations if v.get("severity") != "warning"
            ],
            warning_violations=[
                v for v in share_violations
                if v.get("severity") == "warning"
                and not v.get("acknowledged")
            ],
            acknowledged_violations=[
                v for v in share_violations
                if v.get("severity") == "warning"
                and v.get("acknowledged")
            ],
            limit=SHARE_VIOLATION_LIMIT,
            has_source=store.run_has_source_text(_db(), run["id"]),
            file_level_errors=any(
                v.get("row") is None and v.get("severity") != "warning"
                for v in run["violations"]
            ),
        )
    )


def register(bp):
    """Attach the share views to the recurring blueprint."""
    bp.add_url_rule(
        "/runs/<int:run_id>/share", endpoint="create_share",
        view_func=create_share, methods=["POST"])
    bp.add_url_rule(
        "/runs/<int:run_id>/share/<int:link_id>/revoke",
        endpoint="revoke_share", view_func=revoke_share,
        methods=["POST"])
    bp.add_url_rule(
        "/share/<token>", endpoint="share_page",
        view_func=share_page)
    bp.add_url_rule(
        "/share/<token>/<kind>.csv", endpoint="share_download",
        view_func=share_download)
