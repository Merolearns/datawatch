import hashlib
import json
import logging
import os
import secrets
import sqlite3
import time

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    redirect,
    request,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect

import ack_routes
import auth_routes
import builder_routes
import admin_ops
import auth
import checker
import dashboard_routes
import edge
import dbconn
import engine
import events
import mailer
import monitor
import pilot
import support_routes
import recurring
import route_helpers
import store
import trust
import timeutil



# Builder form helpers moved to builder_routes.py (track EX);
# re-exported here for the trust route registration below.
_col = builder_routes._col
ORDERS_CONTRACT = builder_routes.ORDERS_CONTRACT
_to_limit = builder_routes._to_limit
_parse_contract_form = builder_routes._parse_contract_form
_parse_expected_lists_form = (
    builder_routes._parse_expected_lists_form)
_list_rows = builder_routes._list_rows
_builder_list_prefill = builder_routes._builder_list_prefill
_parse_cross_rules_form = builder_routes._parse_cross_rules_form
_rule_rows = builder_routes._rule_rows
_builder_rule_prefill = builder_routes._builder_rule_prefill
_keep_contract_key = builder_routes._keep_contract_key
_builder_prefill = builder_routes._builder_prefill
_CONTRACT_COLUMN_KEYS = builder_routes._CONTRACT_COLUMN_KEYS
CONTRACT_EXPORT_FORMAT = builder_routes.CONTRACT_EXPORT_FORMAT
CONTRACT_IMPORT_MAX_BYTES = (
    builder_routes.CONTRACT_IMPORT_MAX_BYTES)


# Moved to dashboard_routes.py (track FE); re-exported
# here for existing callers.
_sanitize_contract_name = (
    dashboard_routes._sanitize_contract_name)
_parse_contract_import = (
    dashboard_routes._parse_contract_import)


# Moved to auth.py (track EW) so route modules can import it
# without a cycle; re-exported here for existing callers.
login_required = auth.login_required


# Moved to auth_routes.py (track FB); re-exported
# here for existing callers.
LoginRateLimiter = auth_routes.LoginRateLimiter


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


def create_app(db_path=None):
    if db_path is None:
        # DATAWATCH_DB lets the deployed container keep its database on
        # the persistent volume (/data) instead of the app directory.
        db_path = os.environ.get("DATAWATCH_DB") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data", "datawatch.db"
        )

    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    monitor.public_origin()
    app = Flask(__name__)
    # Process start for deploy-grace scoping (track CE):
    # only reservations older than this settle free.
    app.config["_STARTED_AT"] = time.time()
    secret = os.environ.get("DATAWATCH_SECRET")
    if not secret:
        secret = secrets.token_hex(32)
        app.logger.warning(
            "DATAWATCH_SECRET is not set; using an ephemeral secret "
            "(sessions will not survive a restart)."
        )
    app.config["SECRET_KEY"] = secret
    # Secret rotation window (track BJ): the previous secret
    # only verifies create tokens and claim fingerprints
    # issued before rotation; new ones always use the
    # current secret and its key id. Remove the previous
    # pair after seven days, the longest token/claim life.
    app.config["SECRET_KEY_PREVIOUS"] = os.environ.get(
        "DATAWATCH_SECRET_PREVIOUS", "")
    # Ops webhook for previous-secret overdue alerts
    # (track BR); monitor reads the env var directly, this
    # copy only lets the ops page say whether alerts are
    # configured. The URL itself is never rendered.
    app.config["OPS_WEBHOOK_URL"] = os.environ.get(
        "DATAWATCH_OPS_WEBHOOK_URL", "")
    # Blank means unset: deploy templates often define
    # variables empty, and the defaults are the documented
    # fresh-install labels. Surrounding whitespace (a stray
    # carriage return from an env file) is trimmed; inner
    # whitespace still refuses below.
    app.config["SECRET_KEY_ID"] = os.environ.get(
        "DATAWATCH_SECRET_KEY_ID", "").strip() \
        or store.DEFAULT_KEY_ID
    app.config["SECRET_KEY_PREVIOUS_ID"] = os.environ.get(
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID", "").strip() \
        or store.DEFAULT_PREVIOUS_KEY_ID
    if not app.config["SECRET_KEY_PREVIOUS"] and \
            not store.valid_key_id_format(
                app.config["SECRET_KEY_PREVIOUS_ID"]):
        app.logger.warning(
            "DATAWATCH_SECRET_PREVIOUS_KEY_ID is not a "
            "valid key id; it labels nothing until a "
            "previous secret is configured, and startup "
            "will refuse then. Fix the label now.")
    # Fail closed on unusable key ids (track BN): an
    # invalid or duplicate label would silently break
    # token verification or rotation, so refuse to start
    # with a plain operator message instead of warning.
    app.config["SECRET_KEY_PREVIOUS_SINCE"] = os.environ.get(
        "DATAWATCH_SECRET_PREVIOUS_SINCE", "").strip()
    app.config["SECRET_KEY_PREVIOUS_OVERRIDE"] = \
        os.environ.get(
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
            "").strip() == "1"
    # Optional override expiry (track BP): past this date
    # the override stops holding the window open, at
    # startup and in the live verification check.
    app.config["SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"] = \
        os.environ.get(
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL",
            "").strip()
    config_error = store.key_config_error(
        app.config["SECRET_KEY_ID"],
        app.config["SECRET_KEY_PREVIOUS"],
        app.config["SECRET_KEY_PREVIOUS_ID"],
        current_secret=secret)
    if config_error:
        raise RuntimeError(
            "Refusing to start: " + config_error)
    # Previous-secret retirement guard (track BO): warn
    # past the seven-day window, refuse past fourteen
    # without the explicit override.
    corrected_since = ""
    if app.config["SECRET_KEY_PREVIOUS"]:
        # A recorded correction newer than the env date
        # is what startup judges (track BV), so fixing
        # the date on the ops page is enough to restart;
        # the mismatch warning stays until the env
        # variable matches.
        corrected_since = \
            store.corrected_previous_secret_since(
                db_path,
                app.config["SECRET_KEY_PREVIOUS"])
    guard_error, guard_warning = \
        store.previous_secret_guard(
            app.config["SECRET_KEY_PREVIOUS"],
            app.config["SECRET_KEY_PREVIOUS_SINCE"],
            override=app.config[
                "SECRET_KEY_PREVIOUS_OVERRIDE"],
            override_until=app.config[
                "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"],
            corrected_since=corrected_since)
    if guard_error:
        raise RuntimeError(
            "Refusing to start: " + guard_error)
    if guard_warning:
        app.logger.warning("%s", guard_warning)
    if not app.config["SECRET_KEY_PREVIOUS"] and (
            app.config["SECRET_KEY_PREVIOUS_SINCE"]
            or app.config["SECRET_KEY_PREVIOUS_OVERRIDE"]
            or app.config[
                "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"]):
        app.logger.warning(
            "DATAWATCH_SECRET_PREVIOUS_SINCE or "
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE is set "
            "without DATAWATCH_SECRET_PREVIOUS. Remove "
            "the leftover variables so the next rotation "
            "does not inherit a stale date or override.")
    if app.config["SECRET_KEY_PREVIOUS"] and \
            app.config["SECRET_KEY_PREVIOUS_OVERRIDE"]:
        app.logger.warning(
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE is on: "
            "the previous secret may stay past fourteen "
            "days. Remove the previous secret, its key "
            "id, its date, and the override together as "
            "soon as the window ends.")
    app.config["DB_PATH"] = db_path
    # Mail cap and circuit state persist in the app database by
    # default (track CI), no extra environment variable needed.
    mailer.set_db_path(db_path)
    if app.config["SECRET_KEY_PREVIOUS"]:
        # Record the first sighting at startup, not first
        # token use, so a dormant previous secret does not
        # get a fresh clock when first exercised (track BP
        # review). Best effort: verification fails closed
        # without a date if this cannot be recorded.
        try:
            store.record_previous_secret_sighting(
                db_path,
                app.config["SECRET_KEY_PREVIOUS"],
                app.config["SECRET_KEY_PREVIOUS_ID"])
        except sqlite3.Error:
            app.logger.warning(
                "previous secret sighting could not be "
                "recorded at startup")
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    # Static assets are referenced through versioned URLs (static_url),
    # so they can cache for a year; a changed file gets a new URL.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 31536000
    app.config.update(
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    _static_versions = {}

    def static_url(filename):
        """Versioned static URL: /static/style.css?v=<content hash>.

        Paired with the one-year SEND_FILE_MAX_AGE_DEFAULT, browsers
        cache assets across pages and deploys, and a changed file is
        picked up immediately because its URL changes. A content hash
        (not mtime) keeps the URL stable across container rebuilds
        that reset file timestamps.
        """
        version = _static_versions.get(filename)
        if version is None:
            try:
                with open(os.path.join(app.static_folder, filename),
                          "rb") as fh:
                    version = hashlib.sha256(fh.read()).hexdigest()[:12]
            except OSError:
                version = "0"
            _static_versions[filename] = version
        return url_for("static", filename=filename, v=version)

    @app.context_processor
    def _static_context():
        # Server-rendered so the print margin date works without
        # JavaScript. It changes once a day, so identical requests
        # on the same day still return identical bodies.
        today = timeutil.utc_now()
        return {
            "static_url": static_url,
            "describe_cross_rule": engine.describe_cross_rule,
            "print_date": today.strftime("Printed %Y-%m-%d UTC"),
        }

    # Edge behavior first, so the HTTPS redirect runs before CSRF body
    # parsing and security headers wrap every response. See edge.py.
    edge.register_edge(app)

    @app.before_request
    def _remember_authenticated_request():
        g.authenticated_request = bool(session.get("user_id"))

    @app.after_request
    def _private_responses(response):
        if request.endpoint != "static" and (
            g.get("authenticated_request") or session.get("user_id")
            or request.path.startswith("/api/")
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    csrf = CSRFProtect(app)
    app.register_blueprint(checker.bp)
    app.register_blueprint(recurring.bp)
    app.register_blueprint(pilot.bp)
    support_routes.register(app)
    # The ingest API authenticates with API keys, not cookies, so CSRF
    # tokens do not apply there.
    csrf.exempt(recurring.api_bp)
    app.register_blueprint(recurring.api_bp)

    # Create tables on first request, not at import time, so importing the
    # app (e.g. during test collection) leaves no database file behind.
    @app.before_request
    def _ensure_db():
        if "new_share_url" in session:
            session.pop("new_share_url")
        if not app.config.get("_DB_READY"):
            store.init_db(db_path)
            # Deploy grace (track CE): password-check
            # reservations left by the previous process
            # settle free once instead of consuming the
            # interrupted-check allowance.
            store.settle_interrupted_reservations(
                db_path,
                started_before=app.config["_STARTED_AT"])
            app.config["_DB_READY"] = True

    # Drop the login if the account is gone or its password changed since
    # this session signed in. Runs before every other per-request hook.
    app.before_request(trust.validate_session(db_path))

    _measurement_hooks(app)
    admin_ops.register(app)
    _render_dataset = ack_routes.render_dataset

    # Unread alert count for the nav bar, on every page when logged in.
    @app.before_request
    def _load_unread_alerts():
        g.unread_alerts = 0
        g.guard_notice = False
        if request.endpoint in ("static", "healthz", "favicon"):
            return
        if session.get("user_id"):
            try:
                g.unread_alerts = store.unread_alert_count(db_path, session["user_id"])
                g.guard_notice = store.guard_notice_pending(
                    db_path, session["user_id"]
                )
            except sqlite3.Error:
                g.unread_alerts = 0
                g.guard_notice = False

    @app.before_request
    def _beta_acceptance_gate():
        # Track DP: new accounts accept beta terms before
        # creating a dataset. Grandfathered accounts (no
        # required row) are never blocked.
        if request.method != "POST" or not session.get("user_id"):
            return None
        path = request.path
        # The synthetic sample dataset is exempt: it is the
        # safe file the pilot terms ask for.
        creating = path in (
            "/datasets/new",
            "/datasets/import-contract",
        ) or (path.startswith("/datasets/")
              and path.endswith(
                  ("/clone", "/run", "/fetch-now")))
        if not creating:
            return None
        try:
            user = store.get_user_by_id(
                db_path, session["user_id"]) or {}
            state = pilot.beta_acceptance_state(
                db_path, session["user_id"],
                session.get("username"),
                created_at=user.get("created_at"))
        except sqlite3.Error:
            return None
        if state["blocked"]:
            return redirect(
                "/beta-accept?next=/datasets/new")
        return None

    @app.route("/healthz")
    def healthz():
        # App up + SQLite readable. No login: the deploy health check and
        # the container HEALTHCHECK hit this. A DB failure is a 503.
        try:
            conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
            try:
                conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name='users'"
                ).fetchone()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - health check must not raise
            return jsonify({"status": "error", "error": str(e)}), 503
        return jsonify({"status": "ok"})

    # Registered here, where these routes originally sat, so
    # rule order is preserved exactly (track FE).
    dashboard_routes.register_dashboard(app)

    # Registered here, where these routes originally
    # sat, so rule order is preserved exactly
    # (track FB).
    auth_routes.register(app)

    # Registered here, where these routes originally sat, so
    # rule order is preserved exactly (track EX).
    builder_routes.register(app)








    _token_epoch = route_helpers.token_epoch
    _secret_ring_kwargs = route_helpers.secret_ring_kwargs
    _issue_create_token = route_helpers.issue_create_token
    _valid_create_token = route_helpers.valid_create_token
    _stale_legit_create_token = (
        route_helpers.stale_legit_create_token)
    _resolve_create_token = route_helpers.resolve_create_token

    # rule order is preserved exactly (track EW).
    ack_routes.register(app)

    # Registered here, where these routes originally sat, so
    # rule order is preserved exactly (track FE).
    dashboard_routes.register_runs(app)

    trust.register_routes(app, db_path, login_required, _parse_contract_form,
                          _render_dataset, LoginRateLimiter(),
                          rule_rows=_rule_rows,
                          builder_rule_prefill=_builder_rule_prefill,
                          list_rows=_list_rows,
                          builder_list_prefill=_builder_list_prefill,
                          builder_prefill=_builder_prefill)

    # Scheduled monitoring runs while the server is running. One thread per
    # app, started once; skipped entirely when DATAWATCH_NO_SCHEDULER=1
    # (tests set this so test apps never spawn threads).
    if os.environ.get("DATAWATCH_NO_SCHEDULER") != "1" and not app.config.get(
        "_SCHEDULER_STARTED"
    ):
        monitor.start_scheduler(db_path)
        app.config["_SCHEDULER_STARTED"] = True

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5001,
        debug=os.environ.get("DATAWATCH_DEBUG") == "1",
    )
