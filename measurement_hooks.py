"""First-party measurement hooks for the Flask app.

Extracted from app.py (track MR). app re-exports
_measurement_hooks identically, so create_app wiring is
unchanged. measurement_hooks is canonical for patching the
moved name. The hooks only observe: every failure is logged
and swallowed so measurement never breaks a request.
"""

import json
import os
import secrets
import time

from flask import Response, abort, g, request, session

import checker
import edge
import events
import route_helpers
import store


def _measurement_hooks(app):
    """Observe rendered checker results without changing the checker or its parsers."""
    from flask import template_rendered
    from markupsafe import escape
    from urllib.parse import urlsplit

    safe_emit = route_helpers.measurement_emit

    def prepare_measurement_context():
        ctx = {}
        g.measurement_token = events.context.set(ctx)
        public = request.endpoint in (
            "dashboard",
            "checker.check",
            "checker.template_page",
            "checker.examples_index",
            "checker.example_page",
            "checker.save",
            "register",
            "login",
            "recurring.share_page",
            "measurement_download",
        )
        if request.endpoint == "dashboard" and session.get("user_id"):
            public = False
        if (
            request.endpoint == "checker.template_page"
            and (request.view_args or {}).get("slug") not in checker.TEMPLATES
        ):
            public = False
        if (
            request.endpoint == "checker.example_page"
            and (request.view_args or {}).get("slug") not in checker.EXAMPLES
        ):
            public = False
        if public:
            session.setdefault("measurement_anon", secrets.token_urlsafe(32))
        ctx["anon_id_hash"] = events.anon_hash(session.get("measurement_anon"))
        ctx["viewer_user_id"] = session.get("user_id")
        if session.get("user_id"):
            user = store.get_user_by_id(app.config["DB_PATH"], session["user_id"])
            ctx["source"] = user["measurement_source"] if user else "organic"
        if request.endpoint == "dataset_new":
            if (
                request.method == "POST"
                and request.form.get("contract_origin") == "template"
                and request.form.get("template_slug") in checker.TEMPLATES
            ):
                ctx["origin"] = "template"
                ctx["template_slug"] = request.form.get("template_slug")
                variant = request.form.get("template_variant")
                ctx["template_variant"] = (
                    variant if variant in checker.TEMPLATE_VARIANTS else None
                )
            elif (
                request.method == "POST"
                and request.form.get("contract_origin") == "example"
                and request.form.get("example_slug") in checker.EXAMPLES
            ):
                ctx["origin"] = "example"
                ctx["template_slug"] = request.form.get("example_slug")
            elif (
                request.method == "POST"
                and request.form.get("contract_origin") == "inferred"
            ):
                ctx["origin"] = "inferred"
            else:
                ctx["origin"] = "manual"
        if request.endpoint == "dataset_edit":
            ctx["origin"] = "manual"
        if request.endpoint == "checker.save" or (
            request.endpoint in ("register", "login")
            and session.get("pending_contract_token")
        ):
            slug = (
                events.slug(request.form.get("template"))
                if request.endpoint == "checker.save"
                else None
            ) or session.get("measurement_last_slug")
            ctx["template_slug"] = slug
            ctx["origin"] = (
                "template"
                if slug in checker.TEMPLATES
                else "example"
                if slug in checker.EXAMPLES
                else "inferred"
                if slug == "inferred"
                else "checker_save"
            )
            variant = (
                request.form.get("template_variant")
                if request.endpoint == "checker.save"
                else session.get("measurement_template_variant")
            )
            ctx["template_variant"] = (
                variant
                if slug in checker.TEMPLATES
                and variant in checker.TEMPLATE_VARIANTS
                else None
            )
        if public and not app.config.get("_MEASUREMENT_PRUNED"):
            try:
                with events.connect(app.config["DB_PATH"]) as conn:
                    events.prune(conn)
                app.config["_MEASUREMENT_PRUNED"] = True
            except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
                app.logger.warning("measurement failure: %s", type(exc).__name__)

    @app.before_request
    def measurement_context():
        if request.endpoint in ("static", "healthz", "favicon"):
            return
        try:
            prepare_measurement_context()
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)

    @app.teardown_request
    def measurement_teardown(error):
        token = g.pop("measurement_token", None)
        if token is not None:
            events.context.reset(token)

    def rendered(sender, template, context, **extra):
        if request.endpoint != "checker.check" or request.method != "POST":
            return
        try:
            if template.name == "check_result.html":
                template_slug = events.slug(request.form.get("template")) or "inferred"
                filename = (
                    request.files.get("file").filename
                    if request.files.get("file")
                    else ""
                )
                ext = os.path.splitext(filename or "")[1].lower()
                g.measurement_completed = dict(
                    events.result_properties(context["result"]),
                    template_slug=template_slug,
                    file_type=ext[1:] if ext in (".csv", ".xlsx", ".json", ".ndjson") else "unknown",
                )
                if context.get("suggestion_slug"):
                    g.measurement_suggestion = context["suggestion_slug"]
            elif context.get("error"):
                message = context["error"].lower()
                failure = "other"
                if "choose a csv" in message:
                    failure = "missing_file"
                elif "busy" in message:
                    failure = "busy"
                elif (
                    "too large" in message
                    or "characters of cell text" in message
                    or "columns" in message
                    or "cells; the free checker reads up to" in message
                ):
                    failure = "too_large"
                elif "hour" in message or "wait a while" in message:
                    failure = "rate_limited"
                elif "rows" in message and (
                    "limit" in message or "more than" in message or "up to" in message
                ):
                    failure = "row_cap"
                else:
                    failure = "parse_error"
                g.measurement_failure = failure
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)

    app.extensions["measurement_render_receiver"] = rendered
    template_rendered.connect(rendered, app)

    @app.after_request
    def measurement_response(response):
        try:
            endpoint = request.endpoint
            if (
                endpoint == "checker.check"
                and response.status_code == 413
                and not hasattr(g, "measurement_token")
            ):
                # CSRF can reject the body before the normal first-request hooks.
                if not app.config.get("_DB_READY"):
                    store.init_db(app.config["DB_PATH"])
                    app.config["_DB_READY"] = True
                prepare_measurement_context()
            if request.method == "GET" and response.status_code == 200:
                page = {
                    "checker.check": "checker",
                    "checker.template_page": "template",
                    "checker.examples_index": "example",
                    "checker.example_page": "example",
                }.get(endpoint)
                if endpoint == "dashboard" and not session.get("user_id"):
                    page = "landing"
                if page:
                    template_slug = events.slug((request.view_args or {}).get("slug"))
                    ref = urlsplit(request.referrer or "")
                    host = (ref.hostname or "").lower()
                    if not request.referrer:
                        ref_class = "direct"
                    elif host == request.host.split(":")[0].lower():
                        ref_class = "internal"
                    elif any(
                        host == h or host.endswith("." + h)
                        for h in ("google.com", "bing.com", "duckduckgo.com")
                    ):
                        ref_class = "search"
                    elif any(
                        host == h or host.endswith("." + h)
                        for h in (
                            "linkedin.com",
                            "facebook.com",
                            "twitter.com",
                            "x.com",
                            "reddit.com",
                        )
                    ):
                        ref_class = "social"
                    else:
                        ref_class = "other"
                    safe_emit(
                        "checker_page_view",
                        dict(
                            page=page,
                            template_slug=template_slug,
                            referrer_class=ref_class,
                            utm_source=request.args.get("utm_source"),
                        ),
                    )
                    if page in ("template", "example"):
                        session["measurement_signup_source"] = (
                            "template_page" if page == "template" else "example_page"
                        )
                        session["measurement_template_slug"] = template_slug
                        session["measurement_template_at"] = time.time()
            if endpoint == "checker.check" and request.method == "POST":
                completed = g.get("measurement_completed")
                if completed and response.status_code == 200:
                    safe_emit("checker_run_completed", completed)
                    if g.get("measurement_suggestion"):
                        safe_emit(
                            "checker_template_suggested",
                            {"template_slug": g.measurement_suggestion},
                        )
                    session["measurement_last_slug"] = completed["template_slug"]
                    session["measurement_run_at"] = time.time()
                    # Reuse the result form's CSRF token. This adds no new cookie.
                    script = '<script nonce="' + edge.csp_nonce() + '">document.querySelectorAll(\'[data-download]\').forEach(function(b){b.addEventListener(\'click\',function(){var t=document.querySelector(\'input[name="csrf_token"]\');fetch(\'/measurement/download\',{method:\'POST\',credentials:\'same-origin\',keepalive:true,headers:{\'Content-Type\':\'application/json\',\'X-CSRFToken\':t?t.value:\'\'},body:JSON.stringify({kind:b.dataset.download,template_slug:SLUG})}).catch(function(){});});});</script>'
                    script = script.replace(
                        "SLUG", json.dumps(completed["template_slug"])
                    )
                    response.set_data(
                        response.get_data().replace(
                            b"</body>", script.encode() + b"</body>"
                        )
                    )
                elif response.status_code >= 400:
                    failure = (
                        "too_large"
                        if response.status_code == 413
                        else g.get("measurement_failure", "other")
                    )
                    safe_emit(
                        "checker_run_failed",
                        dict(
                            template_slug="unknown"
                            if response.status_code == 413
                            else (
                                events.slug(request.form.get("template")) or "inferred"
                            ),
                            failure_class=failure,
                        ),
                    )
            if endpoint == "checker.save" and session.get("pending_contract_token"):
                session["measurement_signup_source"] = "checker_save"
                session["measurement_template_slug"] = session.get(
                    "measurement_last_slug"
                )
                session["measurement_template_at"] = time.time()
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)
        return response

    @app.route("/measurement/download", methods=["POST"])
    def measurement_download():
        if request.headers.get("Origin"):
            origin = urlsplit(request.headers["Origin"])
            # Caddy terminates HTTPS, so Flask may see an HTTP upstream request.
            if (
                origin.netloc.lower() != request.host.lower()
                or origin.scheme not in (request.scheme, "https")
                or origin.path not in ("", "/")
                or origin.query
                or origin.fragment
            ):
                abort(400)
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            abort(400)
        recent = session.get("measurement_run_at", 0)
        if (
            not isinstance(recent, (int, float))
            or not 0 <= time.time() - recent <= 1800
        ):
            abort(400)
        if payload.get("kind") not in ("clean", "bad", "violations") or payload.get(
            "template_slug"
        ) != session.get("measurement_last_slug"):
            abort(400)
        times = [
            t
            for t in session.get("measurement_download_times", [])
            if time.time() - t < 3600
        ]
        if len(times) >= 60:
            abort(429)
        session["measurement_download_times"] = times + [time.time()]
        safe_emit(
            "checker_download",
            dict(kind=payload["kind"], template_slug=payload["template_slug"]),
        )
        return "", 204

    @app.route("/admin/measurement")
    def measurement_report():
        user = store.get_user_by_id(app.config["DB_PATH"], session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        try:
            with events.connect(app.config["DB_PATH"]) as conn:
                content = events.report(conn, request.args.get("week"))
        except ValueError:
            abort(400)
        response = Response(
            "<!doctype html><title>Measurement</title><pre>"
            + str(escape(content))
            + "</pre>",
            mimetype="text/html",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    return safe_emit
