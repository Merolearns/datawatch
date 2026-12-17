"""Public checker routes (track GH).

Extracted from checker.py: the landing/check/template/example/save
routes, the anonymous-check gate, pending-contract claim, and the
public info pages (api docs, accessibility, changelog, robots,
sitemap). checker.py keeps parsing, inference, and sanitizing and
re-exports every name here, so existing callers are unchanged.

The blueprint is defined here first, then checker core is imported;
route bodies read core helpers through the checker module at call
time, so patching checker.read_upload and friends keeps working.
checker_routes is canonical for patching the route helpers.
"""

import collections
import csv
import io
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import escape

import changelog
import engine
import store

bp = Blueprint("checker", __name__)



def claim_pending_contract(db_path, user_id):
    """After login/register: turn a pending contract into a dataset.
    Returns the dataset URL, or None when there is nothing pending.

    The session cookie carries only a random token; the contract waits in
    the database, is deleted on claim, and is ignored once expired."""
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


# ---- routes -------------------------------------------------------------------


def _form_page(template_name, slug=None, error=None, status=200):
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


def landing():
    return _form_page("landing.html")


def _rate_limited():
    # Throttle per session cookie. The app does not trust client IP headers
    # (no proxy-fix config), and clearing cookies bypasses this limit, so it
    # only slows one well-behaved visitor. The process-wide gate (_admit:
    # concurrency plus CHECKER_GLOBAL_HOURLY) is what bounds total volume,
    # alongside the size, row, and column caps.
    limit = current_app.config.get("CHECKER_RATE_LIMIT", 20)
    now = time.time()
    recent = [t for t in session.get("check_times", []) if now - t < 3600]
    if len(recent) >= limit:
        session["check_times"] = recent
        return True
    session["check_times"] = recent + [now]
    return False


_gate_lock = threading.Lock()


def _gate():
    # Process-wide state for POST /check. Production runs one gunicorn worker
    # with several threads, so per-app state plus a lock covers every request.
    return current_app.extensions.setdefault(
        "checker_gate", {"active": 0, "times": collections.deque()}
    )


def _admit():
    """Nonblocking: take a check slot, or return the reason there is none.
    CHECKER_MAX_CONCURRENT leaves the other threads free for the dashboard;
    CHECKER_GLOBAL_HOURLY caps admitted checks across all visitors."""
    max_active = current_app.config.get("CHECKER_MAX_CONCURRENT", 2)
    hourly = current_app.config.get("CHECKER_GLOBAL_HOURLY", 600)
    now = time.monotonic()
    with _gate_lock:
        gate = _gate()
        times = gate["times"]
        while times and now - times[0] >= 3600:
            times.popleft()
        if len(times) >= hourly:
            return (
                "The free checker has reached its hourly limit. Please try again later."
            )
        if gate["active"] >= max_active:
            return "The checker is busy right now. Please try again in a moment."
        gate["active"] += 1
        times.append(now)
    return None


def _release():
    with _gate_lock:
        _gate()["active"] -= 1


@bp.after_request
def _no_store(resp):
    # Check results echo the visitor's rows; keep them out of every cache.
    if request.method == "POST" and request.endpoint == "checker.check":
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Pragma"] = "no-cache"
    return resp


@bp.route("/check", methods=["GET", "POST"])
def check():
    if request.method == "GET":
        return _form_page("check.html")
    slug = request.form.get("template", "infer")
    slug = slug if _core._entry(slug) is not None else None
    page = "example.html" if slug in _core.EXAMPLES else "check.html"
    if _rate_limited():
        return _form_page(
            page,
            slug,
            "You have run a lot of checks this hour. "
            "Please wait a while and try again.",
            429,
        )
    busy = _admit()
    if busy:
        return _form_page(page, slug, busy, 429)
    try:
        return _check_upload(page, slug)
    except engine.ValidationBusy as exc:
        return _form_page(page, slug, str(exc), 429)
    finally:
        _release()


@engine.validation_job
def _check_upload(page, slug):
    upload = request.files.get("file")
    has_upload = bool(upload and upload.filename)
    paste_text = request.form.get("paste_text", "")
    has_paste = bool(paste_text.strip())
    if has_upload and has_paste:
        return _form_page(
            page, slug, "Choose a file or paste text, not both.", 400
        )
    if not has_upload and not has_paste:
        return _form_page(
            page,
            slug,
            "Choose a CSV, XLSX, JSON, or NDJSON file, or paste CSV, "
            "TSV, JSON, or NDJSON text to check.",
            400,
        )
    # A re-run with suggested checks posts the inferred contract back
    # with the rows serialized as CSV. The contract is untrusted input
    # and goes through the same whitelist as a saved contract; it only
    # ever checks the visitor's own rows, which are still not stored.
    contract = None
    applied = []
    raw_contract = request.form.get("contract_json", "") if slug is None else ""
    try:
        if has_upload:
            header, rows, source_info = _core.read_upload(upload.filename, upload.read())
            filename = engine.shorten(upload.filename, engine.MAX_FILENAME)
        elif raw_contract:
            # Re-run rows were serialized as comma CSV by the result
            # page; force that dialect so semicolons or tabs inside
            # values cannot split columns on the way back in.
            header, rows, source_info = _core.read_csv(
                paste_text.encode("utf-8"), delimiter=","
            )
            filename = engine.shorten(
                request.form.get("filename", "") or "pasted.csv",
                engine.MAX_FILENAME,
            )
        else:
            header, rows, source_info, filename = _core.read_paste(paste_text)
    except _core.CheckError as e:
        return _form_page(page, slug, str(e), 400)
    if raw_contract:
        try:
            parsed = (
                json.loads(raw_contract)
                if len(raw_contract) <= _core.SAVE_FIELD_MAX
                else None
            )
        except (ValueError, RecursionError):
            parsed = None
        contract = _core.sanitize_contract(parsed)
        if contract is None:
            return _form_page(
                page,
                slug,
                "That contract could not be read. Check the file again.",
                400,
            )
        indexes = []
        for value in request.form.getlist("apply_suggestion"):
            try:
                indexes.append(int(value))
            except ValueError:
                continue
        contract, applied = _core.apply_suggestions(
            contract, _core.suggest_checks(header, rows, contract), indexes
        )
    try:
        contract, result, info = _core.run_check(
            slug, filename, header, rows, contract=contract
        )
    except ValueError as exc:
        return _form_page(page, slug, str(exc), 400)
    suggestion = _core.suggest_template(header) if slug is None else None
    bad = result["bad_rows"]
    payload = {
        "header": header,
        "rows": rows,
        "bad": bad,
        "violations": [
            [v["row"] or "", v["column"], v["rule"], v["message"], v["value"] or ""]
            for v in result["violations"]
        ],
    }
    if result["violations_truncated"]:
        payload["violations"].append(["", "", "truncated", engine.truncation_notice(result), ""])
    inferred = slug is None
    suggestions = _core.suggest_checks(header, rows, contract) if inferred else []
    rerun_csv = ""
    if inferred and suggestions:
        # Rows are never stored, so the re-run form carries them back
        # as CSV text in the page, under the same caps on the way in.
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        writer.writerows(rows)
        rerun_csv = buf.getvalue()
    return render_template(
        "check_result.html",
        templates=_core.TEMPLATES,
        tpl=_core._entry(slug),
        slug=slug,
        filename=filename,
        result=result,
        contract=contract,
        save_json=json.dumps(_core._compact(contract)),
        info=info,
        source_info=source_info,
        payload=payload,
        bad_count=len(bad),
        shown=result["violations"][:200],
        suggestion_slug=suggestion[0] if suggestion else None,
        suggestion_tpl=_core.TEMPLATES[suggestion[0]] if suggestion else None,
        suggestion_matched=suggestion[1] if suggestion else 0,
        suggestion_headers=suggestion[2] if suggestion else 0,
        inferred=inferred,
        check_suggestions=suggestions,
        applied_suggestions=applied,
        rerun_csv=rerun_csv,
        contract_json=json.dumps(_core._compact(contract)),
    )


@bp.route("/check/<slug>")
def template_page(slug):
    if slug not in _core.TEMPLATES:
        abort(404)
    return _form_page("check.html", slug)


@bp.route("/examples")
def examples_index():
    return render_template(
        "examples.html",
        examples=_core.EXAMPLES,
        canonical_url=public_base() + "/examples",
    )


@bp.route("/examples/<slug>")
def example_page(slug):
    if slug not in _core.EXAMPLES:
        abort(404)
    return _form_page("example.html", slug)


@bp.route("/examples/<slug>/sample.csv")
def example_sample(slug):
    ex = _core.EXAMPLES.get(slug)
    if ex is None:
        abort(404)
    return Response(
        ex["sample"],
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{slug}-sample.csv"'
        },
    )


@bp.route("/check/save", methods=["POST"])
def save():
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


_DEFAULT_PUBLIC_HOSTS = "datawatch.40.160.149.104.nip.io,localhost,127.0.0.1"
_PUBLIC_HOSTNAME = r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.?"


def public_base():
    """Canonical origin for public URLs, without a trailing slash.

    Caddy terminates TLS, so request.url_root says http. Forwarded headers
    are deliberately not trusted. DATAWATCH_BASE_URL (for example
    https://datawatch.example) wins when it is a valid http(s) origin;
    otherwise use DATAWATCH_URL_SCHEME (default https) and an allowlisted host.
    """
    base = os.environ.get("DATAWATCH_BASE_URL", "").strip().rstrip("/")
    if base:
        try:
            parts = urlsplit(base)
            if (
                parts.scheme in ("http", "https")
                and parts.hostname
                and parts.username is None
                and not (parts.path or parts.query or parts.fragment)
                and not any(char.isspace() or ord(char) < 32 for char in base)
                and "\\" not in parts.netloc
                and (parts.port is None or parts.port > 0)
            ):
                return base
        except ValueError:
            pass
        current_app.logger.warning("event=invalid_base_url")
    scheme = os.environ.get("DATAWATCH_URL_SCHEME", "https").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "https"
    configured = os.environ.get("DATAWATCH_ALLOWED_HOSTS", _DEFAULT_PUBLIC_HOSTS)
    allowed = [
        host for entry in configured.split(",")
        if re.fullmatch(_PUBLIC_HOSTNAME, host := entry.strip().lower())
    ] or _DEFAULT_PUBLIC_HOSTS.split(",")
    host = request.headers.get("Host") or request.host
    hostname, separator, port = host.lower().partition(":")
    valid_port = not separator or (
        re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) <= 65535
    )
    if hostname in allowed and valid_port:
        return f"{scheme}://{host}"
    fallback = next(
        (host for host in allowed if host.rstrip(".") not in ("localhost", "127.0.0.1")),
        allowed[0],
    )
    return f"{scheme}://{fallback}"


@bp.app_context_processor
def _public_base_context():
    return {
        "public_base": public_base,
        "describe_cross_rule": engine.describe_cross_rule,
    }


def _public_urls():
    root = public_base()
    return [
        root + p
        for p in (
            "/",
            "/check",
            *(f"/check/{s}" for s in _core.TEMPLATES),
            "/examples",
            *(f"/examples/{s}" for s in _core.EXAMPLES),
            "/api-docs",
            "/changelog",
            "/privacy",
            "/terms",
            "/accessibility",
            "/beta-terms",
            "/account-help",
        )
    ]


@bp.route("/api-docs")
def api_docs():
    return render_template(
        "api_docs.html", canonical_url=public_base() + "/api-docs"
    )


@bp.route("/accessibility")
def accessibility_page():
    return render_template(
        "accessibility.html",
        canonical_url=public_base() + "/accessibility",
    )


@bp.route("/changelog")
def changelog_page():
    return render_template(
        "changelog.html",
        entries=changelog.ENTRIES,
        canonical_url=public_base() + "/changelog",
    )


@bp.route("/robots.txt")
def robots():
    body = f"User-agent: *\nAllow: /\nSitemap: {public_base()}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@bp.route("/sitemap.xml")
def sitemap():
    urls = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in _public_urls())
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'
    )
    return Response(body, mimetype="application/xml")


import checker as _core  # noqa: E402  (core helpers, read at call time;
# imported last so either module can be imported first)
