"""Measurement route views: the download beacon and the admin report.

Extracted from measurement_hooks.py (track NB).
measurement_hooks re-exports register_measurement_routes
identically and calls it at the same point inside
_measurement_hooks, so endpoints, registration order, and
the route table are unchanged. measurement_routes is
canonical for patching the moved name. The views only ever
record bucketed values: no file names, cell values, or
email addresses are stored.
"""

import time
from urllib.parse import urlsplit

from flask import Response, abort, request, session
from markupsafe import escape

import events
import store


def register_measurement_routes(app, safe_emit):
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
