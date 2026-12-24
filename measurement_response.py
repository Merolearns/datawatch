"""After-request measurement handler for the checker.

Extracted from measurement_hooks.py (track NR). The hooks in
measurement_hooks build this handler through
make_response_handler and register it with app.after_request
at the same point as before, so registration order and
behavior are unchanged. measurement_response is canonical
for patching the moved name. The handler only observes:
every failure is logged and swallowed so measurement never
breaks a request. Only bucketed values are recorded: page
classes, a template slug, a referrer class, and a failure
class. No file names, cell values, or emails are kept.
"""

import json
import time
from urllib.parse import urlsplit

from flask import g, request, session

import edge
import events
import store


def make_response_handler(app, safe_emit, prepare_measurement_context):
    """Build the after_request measurement handler bound to app."""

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

    return measurement_response
