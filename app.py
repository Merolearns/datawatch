import hashlib
import logging
import os
import secrets
import sqlite3
import time

from flask import (
    Flask,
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
import mailer
import measurement_hooks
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


# Moved to measurement_hooks.py (track MR); re-exported
# here for existing callers.
_measurement_hooks = measurement_hooks._measurement_hooks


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
