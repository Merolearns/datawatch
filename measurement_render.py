"""Template-rendered measurement receiver for the checker.

Extracted from measurement_hooks.py (track NF). The hooks in
measurement_hooks build this receiver through
make_render_receiver and connect it to the template_rendered
signal, so signal wiring and behavior are unchanged.
measurement_render is canonical for patching the moved name.
The receiver only observes: every failure is logged and
swallowed so measurement never breaks a request. Only
bucketed values are recorded: result properties, a template
slug, a file extension class, and a failure class. No file
names, cell values, or emails are kept.
"""

import os

from flask import g, request

import events


def make_render_receiver(app):
    """Build the template_rendered receiver bound to app."""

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

    return rendered
