"""First-party measurement hooks for the Flask app.

Extracted from app.py (track MR). app re-exports
_measurement_hooks identically, so create_app wiring is
unchanged. measurement_hooks is canonical for patching the
moved name. The hooks only observe: every failure is logged
and swallowed so measurement never breaks a request.
The two route views live in measurement_routes.py
(track NB); register_measurement_routes is re-exported
here identically. The template-rendered receiver lives in
measurement_render.py (track NF) and is built here through
its make_render_receiver factory. The after-request handler
lives in measurement_response.py (track NR) and is built
here through its make_response_handler factory. The
per-request context preparer lives in
measurement_context.py (track NT) and is built here through
its make_context_preparer factory.
"""

from flask import g, request

import events
import measurement_context
import measurement_render
import measurement_response
import measurement_routes
import route_helpers

register_measurement_routes = (
    measurement_routes.register_measurement_routes)

# The factory is bound here at module level because the
# nested before_request hook inside _measurement_hooks is
# also named measurement_context and would shadow the module.
make_context_preparer = (
    measurement_context.make_context_preparer)


def _measurement_hooks(app):
    """Observe rendered checker results without changing the checker or its parsers."""
    from flask import template_rendered

    safe_emit = route_helpers.measurement_emit

    prepare_measurement_context = make_context_preparer(app)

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

    rendered = measurement_render.make_render_receiver(app)

    app.extensions["measurement_render_receiver"] = rendered
    template_rendered.connect(rendered, app)

    app.after_request(
        measurement_response.make_response_handler(
            app, safe_emit, prepare_measurement_context
        )
    )

    measurement_routes.register_measurement_routes(app, safe_emit)

    return safe_emit
