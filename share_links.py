"""Public share links for runs (track GG).

Extracted verbatim from recurring.py: create and revoke share
links, the public share page, and its CSV downloads. Share
tokens are shown once and stored only as SHA-256 hashes.
recurring re-exports every name here and registers these views
on its blueprint in the original position, so endpoint names
(recurring.share_page and friends) and URLs are unchanged.
share_links is canonical for patching these functions.
"""

import csv
import datetime
import io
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
    _csv_safe,
    _db,
    _invalid_attempt,
    _login_required,
    _no_store,
    _now,
    _owned_run,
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


def _public(resp, status=200):
    resp = Response(resp, status=status) if isinstance(resp, str) else resp
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(resp)


def _shared_run(token):
    link = store.get_active_share_link(_db(), token)
    if link is None:
        return None, None
    return link, store.get_run(_db(), link["run_id"])


def _unavailable(*, invalid_token=False):
    retry_after = _invalid_attempt("share") if invalid_token else None
    if retry_after:
        response = _public("Too many unavailable share link requests. Try again later.", 429)
        response.headers["Retry-After"] = str(retry_after)
        return response
    return _public(render_template("share_unavailable.html"), 404)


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


def _csv_download(rows, filename):
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    for row in rows:
        writer.writerow([_csv_safe(cell) for cell in row])
    return _public(
        Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    )


def split_rows(text, bad_row_numbers):
    """Split CSV text into (header, clean rows, bad rows).

    Row numbers are 1-based data rows, counted the way engine.parse_csv_text
    counts them (blank lines skipped), so they match violation rows. The
    shared parser caps bound legacy stored source text as well.
    """
    records = engine.csv_records(text)
    header = next(records, [])
    clean, bad = [], []
    for row_no, row in enumerate(records, 1):
        (bad if row_no in bad_row_numbers else clean).append(row)
    return header, clean, bad

def share_download(token, kind):
    if kind not in ("clean", "bad", "violations"):
        return _unavailable()
    link, run = _shared_run(token)
    if run is None:
        return _unavailable(invalid_token=True)
    if kind == "violations":
        rows = [[
            "row", "column", "rule", "severity", "value", "acknowledged",
        ]]
        rows += [
            [
                v["row"] if v["row"] is not None else "",
                v["column"] or "",
                v["rule"],
                v["severity"],
                v["value"] if v["value"] is not None else "",
                "yes" if v.get("acknowledged") else "",
            ]
            for v in run["violations"]
        ]
        if run["violations_truncated"]:
            rows.append([
                "", "", "truncated", "",
                engine.truncation_notice(run), "",
            ])
        return _csv_download(rows, f"run-{run['id']}-violations.csv")
    text = store.get_run_source_text(_db(), run["id"])
    if text is None:
        return _public(
            Response(
                "The source file for this run is no longer available. "
                "Clean and problem row files cannot be downloaded.",
                status=410,
                mimetype="text/plain",
            )
        )
    bad_numbers = set(run["bad_rows"])
    try:
        header, clean, bad = split_rows(text, bad_numbers)
    except (ValueError, csv.Error) as exc:
        return _public(Response(str(exc), status=413, mimetype="text/plain"))
    return _csv_download(
        [header, *(clean if kind == "clean" else bad)],
        f"run-{run['id']}-{kind}-rows.csv",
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
