"""Public checker routes (track GH).

Extracted from checker.py: the landing/check/template/example
routes, the anonymous-check gate, and the public info pages (api
docs, accessibility, changelog, robots, sitemap). The
save-as-contract group lives in checker_save_routes (track JT).
checker.py keeps parsing, inference, and sanitizing and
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
import threading
import time

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    render_template,
    request,
    session,
)

import engine

bp = Blueprint("checker", __name__)

from checker_save_routes import (  # noqa: E402,F401  (re-exported)
    _create_dataset,
    _form_page,
    claim_pending_contract,
    save,
)
from checker_save_routes import register as register_save_routes  # noqa: E402



# ---- routes -------------------------------------------------------------------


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


register_save_routes(bp)


from public_pages import (  # noqa: E402,F401  (re-exported)
    _DEFAULT_PUBLIC_HOSTS,
    _PUBLIC_HOSTNAME,
    _public_base_context,
    _public_urls,
    accessibility_page,
    api_docs,
    changelog_page,
    public_base,
    robots,
    sitemap,
)

bp.app_context_processor(_public_base_context)
bp.add_url_rule("/api-docs", view_func=api_docs)
bp.add_url_rule("/accessibility", view_func=accessibility_page)
bp.add_url_rule("/changelog", view_func=changelog_page)
bp.add_url_rule("/robots.txt", view_func=robots)
bp.add_url_rule("/sitemap.xml", view_func=sitemap)



import checker as _core  # noqa: E402  (core helpers, read at call time;
# imported last so either module can be imported first)
