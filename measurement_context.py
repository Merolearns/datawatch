"""Per-request measurement context preparation for the checker.

Extracted from measurement_hooks.py (track NT). The hooks in
measurement_hooks build this preparer through
make_context_preparer, call it from the before_request hook,
and pass it to the after-request handler factory, so call
order and behavior are unchanged. measurement_context is
canonical for patching the moved name. The preparer only
observes: failures are logged and swallowed by the callers
so measurement never breaks a request. Only bucketed values
are recorded: an anonymous id hash, a source class, an
origin class, and a template slug. No file names, cell
values, or emails are kept.
"""

import secrets

from flask import g, request, session

import checker
import events
import store


def make_context_preparer(app):
    """Build the measurement context preparer bound to app."""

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

    return prepare_measurement_context
