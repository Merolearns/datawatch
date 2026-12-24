"""Error pages: the shared error renderer and the framework handlers.

Extracted from edge.py (track RB). edge re-exports render_error
identically, so the rate-limit hook wired in edge.register_edge keeps
receiving the same function object it always did, and
measurement_response and the templates keep resolving edge.csp_nonce
and the context processor exactly as before (those stay in edge).
The handlers below are registered by edge.register_edge through
register_error_handlers, at the same point in the wiring as before.

Patch seam: patch edge_errors for the renderer or handler bodies.
The handlers resolve render_error inside this module, so patching
the edge.render_error re-export name does not change them; it does
change what a caller holding the edge module attribute passes on,
which is only the rate-limit hook argument inside register_edge.
"""

from flask import render_template, request, session


def render_error(status, title, message, link=None,
                 focus_heading=False):
    return (
        render_template(
            "error.html", status=status, title=title,
            message=message, link=link,
            focus_heading=focus_heading),
        status,
    )


def register_error_handlers(app):
    @app.errorhandler(400)
    def _bad_request(error):
        # A stale form (track BC): the CSRF token no longer
        # matches the session, usually because the session
        # expired or the form sat open past the token lifetime.
        # The bare framework page gave a keyboard user no skip
        # link, no focus landing, and no recovery path, and
        # said nothing about the builder draft kept in the
        # browser. Name the problem and the way back.
        description = getattr(error, "description", "") or ""
        if "CSRF" in description:
            return render_error(
                400,
                "That form has expired",
                "This submit did not go through, so nothing "
                "changed on your account. The form no longer "
                "matches your signed-in session. Reload the "
                "form page and submit again. If you were "
                "editing a contract, what you typed is kept "
                "as a builder draft in this browser and will "
                "be offered back when you return to the "
                "builder.",
                link=("/", "Return to your datasets"),
                focus_heading=True,
            )
        return render_error(
            400,
            "That request was not valid",
            "The server could not accept that request. Go "
            "back, check what you entered, and try again, or "
            "start from the home page.",
            focus_heading=True,
        )

    @app.errorhandler(404)
    def _not_found(error):
        # Track EB: a signed-in probe of an object route that is
        # not theirs (or does not exist) is audited by endpoint
        # name only, never path, id, or payload, so the record
        # cannot confirm what exists. Plain unknown URLs and
        # anonymous hits are not audited.
        try:
            actor = session.get("user_id")
            rule = request.url_rule
            if actor and rule is not None and request.view_args:
                if {"dataset_id", "run_id", "message_id",
                        "link_id", "alert_id"} & set(request.view_args):
                    import store as _store
                    _store.audit_security_event(
                        app.config["DB_PATH"], actor,
                        "refused_object_access", rule.endpoint)
        except Exception:  # noqa: BLE001 - deliberate: audit logging must never change the 404
            pass
        return render_error(
            404,
            "Page not found",
            "That page does not exist, or the link has expired. "
            "Check the address, or start from the home page.",
        )

    @app.errorhandler(413)
    def _too_large(error):
        return render_error(
            413,
            "That file is too large",
            "Uploads are limited to 5 MB. Split the file or remove "
            "columns you do not need checked, then try again.",
        )

    @app.errorhandler(500)
    def _server_error(error):
        app.logger.exception("event=unhandled_error")
        return render_error(
            500,
            "Something went wrong",
            "The server hit an unexpected error. Your saved contracts "
            "and runs are not affected. Try again in a moment.",
        )
