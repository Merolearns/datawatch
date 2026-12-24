"""Public checker check view and upload handler (track QL).

Extracted from checker_routes.py: the /check view and the
_check_upload handler it delegates to. checker_routes registers
the route on its blueprint in its original position and
re-exports both names, so existing callers are unchanged, and
checker re-exports them onward. checker_check_routes is canonical
for patching these bodies; rebinding them on checker_routes does
not affect leaf-internal calls, and the gate and form-page helpers
the bodies call are this module's own bindings from checker_gate
and checker_save_routes, so patch those names here, not on
checker_routes. Route bodies read core helpers
through the checker module at call time, so patching
checker.read_upload and friends keeps working. Importing this
module alone registers nothing; checker_routes is the
registration entry point.

The core module is reached through the _CoreModule proxy below,
never imported at module level: checker imports checker_routes'
re-export names while checker_routes is still initializing, so a
module-level import of checker from here (checker_routes imports
this leaf early) would close a fatal cycle. The proxy resolves
each attribute on the real checker module at call time, which is
the same moment the bodies run.
"""

import csv
import io
import json

from flask import render_template, request

import engine
from checker_gate import _admit, _rate_limited, _release
from checker_save_routes import _form_page


class _CoreModule:
    """Lazy stand-in for the checker module (see module docstring)."""

    def __getattr__(self, name):
        import checker

        return getattr(checker, name)


_core = _CoreModule()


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


def register(bp):
    bp.add_url_rule("/check", view_func=check, methods=["GET", "POST"])
