import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
from collections import deque

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect

import ack_routes
import builder_routes
import admin_ops
import auth
import checker
import digest
import edge
import dbconn
import engine
import events
import health
import mailer
import monitor
import onboarding
import pilot
import support_routes
import print_identity
import recurring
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


def _sanitize_contract_name(raw):
    """Dataset name from an import: plain text, no controls, bounded."""
    if not isinstance(raw, str):
        return None
    name = "".join(
        ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127
    ).strip()
    return name[:engine.MAX_NAME] or None


def _parse_contract_import(text):
    """Parse an exported contract JSON into a validated contract.

    Accepts the export envelope or a bare contract object. Embedded
    IDs and unknown keys are dropped, the sample marker never carries
    over, and the result goes through the same validation as builder
    entry, pattern safety included. Returns (contract, error).
    """
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None, "That is not valid JSON."
    if not isinstance(payload, dict):
        return None, "Contract JSON must be an object."
    contract_in = payload.get("contract", payload)
    if not isinstance(contract_in, dict):
        return None, "Contract JSON must contain a contract object."
    columns_in = contract_in.get("columns")
    if not isinstance(columns_in, list) or not columns_in:
        return None, "A contract needs at least one column."
    columns = []
    for column in columns_in:
        if not isinstance(column, dict):
            return None, "Invalid contract column."
        cleaned = {
            key: column.get(key)
            for key in _CONTRACT_COLUMN_KEYS
            if _keep_contract_key(column, key)
        }
        for flag in ("required", "unique"):
            if cleaned[flag] is None:
                cleaned[flag] = False
        if cleaned["type"] is None:
            cleaned["type"] = "string"
        columns.append(cleaned)
    name = _sanitize_contract_name(
        payload.get("name") or contract_in.get("name")
    ) or "Imported contract"
    contract = {"name": name, "columns": columns}
    raw_rules = contract_in.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and checker.cross_rule_keys(rule.get("kind")) is not None
        and not set(rule) <= set(checker.cross_rule_keys(rule.get("kind")))
        for rule in raw_rules
    ):
        # An unknown field inside a known rule could be a newer
        # rule option; dropping it would silently change the
        # rule's meaning, so the import refuses instead.
        return None, (
            "Some cross-field rules could not be imported: a rule "
            "carries fields this version does not understand."
        )
    raw_lists = contract_in.get("expected_lists")
    lists = checker.sanitize_expected_lists(raw_lists)
    if raw_lists is not None and lists != raw_lists:
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect.
        return None, (
            "Some expected group lists could not be imported: "
            "check list names and values against the limits."
        )
    rules = checker.sanitize_cross_rules(
        raw_rules,
        {column["name"] for column in columns},
        set(lists),
    )
    if raw_rules is not None and (
        not isinstance(raw_rules, list) or len(rules) != len(raw_rules)
    ):
        return None, (
            "Some cross-field rules could not be imported: check the "
            f"rule kinds, columns, and the {engine.MAX_CROSS_RULES}-rule "
            "limit."
        )
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=name, check_patterns=True)
    except ValueError as exc:
        return None, str(exc)
    return contract, None





# Moved to auth.py (track EW) so route modules can import it
# without a cycle; re-exported here for existing callers.
login_required = auth.login_required


class LoginRateLimiter:
    # In-memory and keyed by design: state resets on restart and
    # is per-process, which is sound only because the Dockerfile runs a
    # single gunicorn worker. Tracked keys are capped so a flood of
    # distinct keys cannot grow the map without bound. One instance
    # keys on (username, client IP) pairs, another on client IPs.
    def __init__(self, max_tracked=10000, limit=5):
        self._failures = {}
        self._lock = threading.Lock()
        self._max_tracked = max_tracked
        self._limit = limit

    def _prune(self, username, now):
        failures = self._failures.get(username)
        if failures is not None:
            while failures and failures[0] <= now - 900:
                failures.popleft()
            if not failures:
                del self._failures[username]
        return failures

    def is_locked(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            return failures is not None and len(failures) >= self._limit

    def record_failure(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            if failures:
                # Already locked: extra failures must not extend the lock
                # or grow the deque.
                if len(failures) < self._limit:
                    failures.append(now)
                return
            while len(self._failures) >= self._max_tracked:
                # Evict the oldest-inserted entry to stay bounded.
                del self._failures[next(iter(self._failures))]
            self._failures[username] = deque([now])

    def reset(self, username):
        with self._lock:
            self._failures.pop(username, None)


def _measurement_hooks(app):
    """Observe rendered checker results without changing the checker or its parsers."""
    from flask import template_rendered
    from markupsafe import escape
    from urllib.parse import urlsplit

    def safe_emit(event_type, properties, **ids):
        try:
            ids.setdefault("user_id", session.get("user_id"))
            with events.connect(app.config["DB_PATH"]) as conn:
                events.record(conn, event_type, properties, **ids)
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)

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
    login_limiter = LoginRateLimiter()
    ip_login_limiter = LoginRateLimiter(limit=30)
    # Aggregate brake: pair/IP limits stop single-address attacks;
    # this high username-only ceiling only bites distributed
    # credential stuffing (100 failures/15min), where a temporary
    # lock is the lesser harm. Success resets pair and aggregate,
    # never the IP counter, so interleaved valid logins cannot
    # refill an attacker's IP budget.
    account_login_limiter = LoginRateLimiter(limit=100)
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

    measurement_emit = _measurement_hooks(app)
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

    def _render_dashboard(
        error=None, status=200, search="", status_filter="all", tag_filter="",
        error_link=None, import_text="", import_filename="",
    ):
        if status_filter not in health.STATUS_FILTERS:
            status_filter = "all"
        search = (search or "").strip()[:120]
        # An unnormalizable tag filter matches nothing rather than
        # silently widening to every dataset: the sentinel can never
        # be a stored tag. The raw text is kept for display only.
        raw_tag = (tag_filter or "").strip()
        normalized_tag = store.normalize_tag(raw_tag)
        tag_filter = normalized_tag or ("\x00" if raw_tag else "")
        datasets = health.sort_health(
            store.dataset_health(db_path, session["user_id"])
        )
        # Search, status, and tag filtering run server-side over the
        # bounded health query (the account dataset quota caps rows).
        visible_datasets = health.filter_health(
            datasets, search, status_filter, tag_filter
        )
        all_tags = sorted(
            {tag for dataset in datasets for tag in dataset.get("tags", [])}
        )
        recent_runs = store.latest_runs(db_path, session["user_id"])
        alerts = store.list_alerts(db_path, session["user_id"], limit=50)
        recent_alerts = [a for a in alerts if not a["acknowledged"]][:5]
        sample_dataset = next(
            (dataset for dataset in datasets if dataset.get("is_sample")), None
        )
        sample_run = None
        if sample_dataset:
            sample_run = next(
                (
                    run
                    for run in recent_runs
                    if run["dataset_id"] == sample_dataset["id"]
                ),
                None,
            )
        return render_template(
            "dashboard.html",
            datasets=visible_datasets,
            total_datasets=len(datasets),
            search=search,
            status_filter=status_filter,
            tag_filter=normalized_tag or raw_tag[:40],
            all_tags=all_tags,
            filtering=bool(search) or status_filter != "all" or bool(raw_tag),
            recent_runs=recent_runs,
            unread_alerts=store.unread_alert_count(db_path, session["user_id"]),
            recent_alerts=recent_alerts,
            sample_dataset=sample_dataset,
            sample_run=sample_run,
            error_link=error_link,
            import_text=import_text,
            import_filename=import_filename,
            beta_state=_beta_state_with_dismiss(db_path),
            problem_count=health.problem_count(datasets),
            first_dataset=datasets[0] if datasets else None,
            import_token=_issue_create_token(),
            error=error,
        ), status

    def _beta_state_with_dismiss(db_path):
        state = pilot.beta_acceptance_state(
            db_path, session["user_id"],
            session.get("username"),
            created_at=(store.get_user_by_id(
                db_path, session["user_id"]) or {}
            ).get("created_at"))
        # Session-only dismiss: hides this reminder level for
        # this sign-in session; escalation or a new session
        # shows it again. Never permanent before the deadline,
        # and never hides the blocked notice past it.
        # Scoped to account + deadline + level, derived
        # server-side: a client cannot pre-dismiss a future
        # level, and switching accounts cannot suppress the
        # next account reminder. Logout clears the session.
        state["reminder_dismissed"] = bool(
            state.get("grandfathered")
            and not state.get("past_deadline")
            and session.get("beta_reminder_dismissed")
            == [session["user_id"], state.get("deadline"),
                state.get("reminder_level")])
        return state

    @app.post("/beta-reminder-dismiss")
    @login_required
    def beta_reminder_dismiss():
        state = pilot.beta_acceptance_state(
            app.config["DB_PATH"], session["user_id"],
            session.get("username"),
            created_at=(store.get_user_by_id(
                app.config["DB_PATH"], session["user_id"])
                or {}).get("created_at"))
        if state.get("grandfathered") \
                and not state.get("past_deadline"):
            session["beta_reminder_dismissed"] = [
                session["user_id"], state.get("deadline"),
                state.get("reminder_level")]
        return redirect("/")

    @app.route("/")
    def dashboard():
        if not session.get("user_id"):
            return checker.landing()
        return _render_dashboard(
            search=request.args.get("q", ""),
            status_filter=request.args.get("status", "all"),
            tag_filter=request.args.get("tag", ""),
        )

    @app.post("/datasets/sample")
    @login_required
    def dataset_sample():
        now = time.time()
        recent = [
            hit
            for hit in session.get("sample_creation_times", [])
            if isinstance(hit, (int, float)) and hit > now - 3600
        ]
        if (
            onboarding.find_sample_dataset(db_path, session["user_id"]) is None
            and len(recent) >= app.config.get("SAMPLE_CREATION_RATE_LIMIT", 5)
        ):
            return _render_dashboard(
                "The sample has been created several times this hour. "
                "Try again later, or start from a good file.",
                429,
            )
        try:
            dataset_id, run_id, created, result = onboarding.create_sample_dataset(
                db_path, session["user_id"]
            )
        except engine.ValidationBusy as exc:
            return _render_dashboard(str(exc), 429)
        except (ValueError, csv.Error) as exc:
            return _render_dashboard(str(exc), 400)
        if created:
            session["sample_creation_times"] = recent + [now]
        if created and result is not None:
            measurement_emit(
                "sample_dataset_created",
                events.result_properties(result),
                dataset_id=dataset_id,
            )
        if run_id is not None:
            return redirect(url_for("run_detail", run_id=run_id))
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    @app.post("/datasets/<int:dataset_id>/sample-delete")
    @login_required
    def dataset_sample_delete(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if (
            dataset is None
            or dataset["user_id"] != session["user_id"]
            or not onboarding.is_sample_dataset(dataset)
        ):
            abort(404)
        if not store.delete_dataset(db_path, dataset_id, session["user_id"]):
            abort(404)
        return redirect(url_for("dashboard"))


    @app.route("/datasets/<int:dataset_id>/contract.json")
    @login_required
    def dataset_contract_export(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        contract = {
            "name": dataset["name"],
            "columns": [
                {
                    key: column.get(key)
                    for key in _CONTRACT_COLUMN_KEYS
                    if _keep_contract_key(column, key)
                }
                for column in dataset["contract"].get("columns", [])
                if isinstance(column, dict)
            ],
        }
        lists = checker.sanitize_expected_lists(
            dataset["contract"].get("expected_lists")
        )
        if dataset["contract"].get("cross_rules"):
            contract["cross_rules"] = checker.sanitize_cross_rules(
                dataset["contract"]["cross_rules"],
                {column["name"] for column in contract["columns"]},
                set(lists),
            )
        if lists:
            contract["expected_lists"] = lists
        payload = {
            "format": CONTRACT_EXPORT_FORMAT,
            "version": 1,
            "name": dataset["name"],
            "contract": contract,
        }
        filename = re.sub(r"[^A-Za-z0-9._-]+", "-", dataset["name"]).strip("-")
        resp = Response(
            json.dumps(payload, indent=2) + "\n",
            mimetype="application/json",
        )
        resp.headers["Content-Disposition"] = (
            f'attachment; filename="{filename or "contract"}-contract.json"'
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/datasets/import-contract")
    @login_required
    def dataset_contract_import():
        # Pasted JSON is handed back on every refusal or
        # conflict below, so recovery never means retyping
        # or re-pasting the contract (track BJ). File uploads
        # are not echoed into the textarea.
        pasted = request.form.get("contract_json", "")
        upload = request.files.get("contract_file")
        # Display name only: basename, bounded. The upload
        # itself is never kept, so every refusal below names
        # the file and asks for it again (track BN).
        import_filename = ""
        if upload is not None and upload.filename:
            import_filename = upload.filename.replace(
                "\\", "/").rsplit("/", 1)[-1]
            import_filename = "".join(
                c for c in import_filename
                if c.isprintable() and c not in
                "\u200b\u200c\u200d\u200e\u200f"
                "\u202a\u202b\u202c\u202d\u202e"
                "\u2066\u2067\u2068\u2069\ufeff").strip()
            if len(import_filename) > 120:
                import_filename = (
                    import_filename[:60] + "..."
                    + import_filename[-57:])
        if upload is not None and upload.filename:
            raw = upload.read(CONTRACT_IMPORT_MAX_BYTES + 1)
            if len(raw) > CONTRACT_IMPORT_MAX_BYTES:
                return _render_dashboard(
                    "Contract JSON is larger than the 1 MB limit.", 400,
                    import_filename=import_filename)
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                return _render_dashboard(
                    "Contract file is not UTF-8 text.", 400,
                    import_filename=import_filename)
        else:
            text = request.form.get("contract_json", "")
            if len(text.encode("utf-8", "ignore")) > CONTRACT_IMPORT_MAX_BYTES:
                return _render_dashboard(
                    "Contract JSON is larger than the 1 MB limit.", 400,
                    import_filename=import_filename)
        if not text.strip():
            return _render_dashboard(
                "Choose a contract JSON file or paste the JSON.", 400,
                import_filename=import_filename)
        contract, error = _parse_contract_import(text)
        if error:
            return _render_dashboard(
                f"Could not import contract: {error}", 400,
                import_text=pasted,
                import_filename=import_filename)
        token, refused, unverified = _resolve_create_token(
            request.form.get("create_token", ""))
        if refused:
            return _render_dashboard(
                "This account has submitted too many forms "
                "that could not be verified, so this import "
                "was not run and nothing was imported. Wait "
                "15 minutes, then reload this page and "
                "submit the import again.",
                429,
                import_text=pasted,
                import_filename=import_filename,
            )
        try:
            dataset_id, create_state = store.create_dataset_once(
                db_path, session["user_id"], contract["name"],
                contract, token, kind="import",
                secret=app.config["SECRET_KEY"],
                **_secret_ring_kwargs(),
            )
        except store.QuotaExceeded as exc:
            return _render_dashboard(
                str(exc), 400, import_text=pasted,
                import_filename=import_filename)
        if create_state == "mismatch":
            original = store.get_dataset(db_path, dataset_id)
            return _render_dashboard(
                "This import form was already submitted and "
                f"created \u201c{original['name']}\u201d. The "
                "contract in this retry is different, so "
                "nothing was imported. Open that dataset "
                f"from your dashboard (it is at "
                f"/datasets/{dataset_id}), or submit the "
                "import again to create a separate dataset; "
                "the first dataset stays as it is either way."
                + ("" if pasted.strip() else
                   " Choose the contract file again first: "
                   "uploads are not kept on this page."),
                409,
                error_link=(
                    url_for("dataset_detail",
                            dataset_id=dataset_id),
                    f"Open \u201c{original['name']}\u201d",
                ),
                import_text=pasted,
                import_filename=import_filename,
            )
        if create_state == "expired":
            return _render_dashboard(
                "This import form was already submitted more "
                "than seven days ago, so it cannot be reused. "
                "Nothing was imported. Check your dashboard "
                "for the dataset it created, or submit the "
                "import again to create a separate dataset.",
                409,
                import_text=pasted,
                import_filename=import_filename,
            )
        if create_state == "gone":
            return _render_dashboard(
                "This import form created a dataset earlier, "
                "but that dataset has since been deleted, so "
                "nothing was restored. Submit the import "
                "again to create a new dataset, or leave "
                "this page to cancel.",
                409,
                import_text=pasted,
                import_filename=import_filename,
            )
        if create_state == "replay":
            return redirect(url_for(
                "dataset_detail", dataset_id=dataset_id,
                notice="already-imported"))
        if unverified:
            return redirect(url_for(
                "dataset_detail", dataset_id=dataset_id,
                notice="unverified-form"))
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    signup_lock = threading.Lock()
    signup_gate = app.extensions["signup_gate"] = {"active": 0, "times": deque()}

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "GET":
            return render_template("auth.html", mode="register", error=None)
        raw_username = request.form.get("username", "")
        username = store.normalize_identity(raw_username) if len(raw_username) <= 256 else ""
        email, email_error = mailer.normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")
        if len(raw_username) > 256:
            error = "Username input can have up to 256 characters."
        elif not 3 <= len(username) <= 64:
            error = "Normalized username must be 3 to 64 characters."
        elif not auth.valid_new_password(password):
            error = auth.NEW_PASSWORD_ERROR
        elif email_error:
            error = email_error
        else:
            error = None
        if error:
            return render_template("auth.html", mode="register", error=error)
        now = time.time()
        recent = [hit for hit in session.get("signup_times", []) if hit > now - 3600]
        if len(recent) >= app.config.get("SIGNUP_RATE_LIMIT", 5):
            return render_template("auth.html", mode="register",
                                   error="Too many signup attempts this hour."), 429
        session["signup_times"] = recent + [now]
        with signup_lock:
            now = time.monotonic()
            times = signup_gate["times"]
            while times and times[0] <= now - 3600:
                times.popleft()
            if (len(times) >= app.config.get("SIGNUP_GLOBAL_HOURLY", 120)
                    or signup_gate["active"] >= app.config.get("SIGNUP_MAX_CONCURRENT", 2)):
                return render_template("auth.html", mode="register",
                                       error="Signup is busy. Try again later."), 429
            signup_gate["active"] += 1
            times.append(now)
        try:
            return _register_user(username, password, email)
        finally:
            with signup_lock:
                signup_gate["active"] -= 1

    def _register_user(username, password, email=None):
        error = None
        try:
            user_id = store.create_user(
                db_path, username, auth.hash_password(password), email=email
            )
            # Fresh cross-tab clear salt per sign-in
            # (track CM): never inherit a salt
            # planted before authentication.
            session.pop("carry_clear_salt", None)
            pilot.mark_beta_acceptance_required(
                db_path, user_id, username)
            if (request.form.get("accept_beta") == "1"
                    and request.form.get(
                        "accept_limits") == "1"):
                pilot.record_beta_acceptance(
                    db_path, user_id, pilot._ip_hash(),
                    username, method="registration")
            session["user_id"] = user_id
            session["username"] = username
            new_user = store.get_user_by_id(db_path, user_id)
            trust.stamp_session(new_user)
            # No-ops until a real mail transport is configured; the
            # address is stored unverified either way.
            trust.send_verification_email(db_path, new_user)
            attribution_at = session.get("measurement_template_at", 0)
            attribution_fresh = (
                isinstance(attribution_at, (int, float))
                and 0 <= time.time() - attribution_at <= 30 * 86400
            )
            measurement_emit(
                "signup_completed",
                {
                    "signup_source": "checker_save"
                    if session.get("pending_contract_token")
                    else session.get("measurement_signup_source", "direct")
                    if attribution_fresh
                    else "direct",
                    "template_slug": session.get("measurement_template_slug")
                    if attribution_fresh
                    or session.get("pending_contract_token")
                    else None,
                },
                user_id=user_id,
            )
            if pilot.beta_acceptance_state(
                    db_path, user_id, username)["blocked"]:
                return redirect("/beta-accept?next=/")
            pending = checker.claim_pending_contract(db_path, user_id)
            return redirect(pending or url_for("dashboard"))
        except ValueError as e:
            error = str(e)
        return render_template("auth.html", mode="register", error=error)

    def _safe_next(value):
        # Local paths only, validated after decoding so encoded
        # slashes and control characters cannot smuggle a host.
        if not value or len(value) > 512:
            return None
        decoded = urllib.parse.unquote(value)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
            return None
        if "\\" in decoded or not decoded.startswith("/"):
            return None
        if decoded.startswith("//") or decoded.startswith("/\\"):
            return None
        parts = urllib.parse.urlsplit(decoded)
        if parts.scheme or parts.netloc:
            return None
        if parts.path in ("/logout", "/login", "/register"):
            return None
        return value

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            username = store.normalize_identity(request.form.get("username", ""))
            password = request.form.get("password", "")
            # Layered throttle: failures lock the (username, client
            # IP) pair at 5 and the client IP alone at 30, both per
            # 15 minutes. Keying the account lock to the pair means
            # an attacker cannot lock a victim out from another
            # address, and the per-IP cap still stops one address
            # spraying many usernames. The 429 wording is identical
            # for unknown usernames, so neither layer enumerates.
            ip_key = hashlib.sha256(
                ("ip:" + edge.client_ip()).encode("utf-8")).digest()
            limiter_key = hashlib.sha256(
                (username + "\x00").encode("utf-8") + ip_key).digest()
            account_key = hashlib.sha256(
                ("account:" + username).encode("utf-8")).digest()
            if (login_limiter.is_locked(limiter_key)
                    or ip_login_limiter.is_locked(ip_key)
                    or account_login_limiter.is_locked(account_key)):
                app.logger.info("event=login_rate_limited")
                return render_template(
                    "auth.html",
                    mode="login",
                    username=username,
                    error="Too many failed login attempts. Try again in 15 minutes.",
                ), 429
            user = store.get_user(db_path, username)
            if user is None:
                # Same PBKDF2 work as a wrong password, so timing
                # does not reveal which usernames exist.
                auth.verify_dummy(password)
                password_ok = False
            else:
                password_ok = auth.verify_password(
                    password, user["password_hash"]
                )
            if not password_ok:
                login_limiter.record_failure(limiter_key)
                ip_login_limiter.record_failure(ip_key)
                account_login_limiter.record_failure(account_key)
                app.logger.info("event=login_failed")
                error = "Wrong username or password."
            else:
                if auth.needs_rehash(user["password_hash"]):
                    store.update_password_hash(
                        db_path, user["id"], auth.hash_password(password)
                    )
                login_limiter.reset(limiter_key)
                account_login_limiter.reset(account_key)
                app.logger.info("event=login_success")
                # Fresh cross-tab clear salt per sign-in
                # (track CM): never inherit a salt
                # planted before authentication.
                session.pop("carry_clear_salt", None)
                session["user_id"] = user["id"]
                session["username"] = user["username"]
                trust.stamp_session(user)
                if pilot.beta_acceptance_state(
                        db_path, user["id"],
                        user["username"])["blocked"]:
                    return redirect("/beta-accept?next=/")
                pending = checker.claim_pending_contract(db_path, user["id"])
                return redirect(
                    pending or _safe_next(request.args.get("next"))
                    or url_for("dashboard"))
        notice = None
        if request.method == "GET" and \
                session.pop("session_invalidated", None):
            notice = (
                "You were signed out because your password "
                "was changed or your session ended. Sign in "
                "again; any builder draft in this browser "
                "will be offered back.")
        return render_template(
            "auth.html", mode="login", error=error,
            notice=notice,
            username=(store.normalize_identity(
                request.form.get("username", ""))
                if request.method == "POST" else ""))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # Registered here, where these routes originally sat, so
    # rule order is preserved exactly (track EX).
    builder_routes.register(app)


    def _token_epoch():
        # Folding the session version in means a password
        # change, which bumps it, invalidates every unclaimed
        # token issued before the change.
        return (
            f"{session.get('session_epoch', '')}:"
            f"{session.get('session_version', 0)}"
        )

    def _secret_ring_kwargs():
        # Live cutoff (track BP): past fourteen days the
        # previous secret stops verifying in this running
        # process too, not only at the next restart.
        return {
            "previous_secret":
                store.previous_secret_for_verification(
                    app.config["DB_PATH"],
                    app.config.get(
                        "SECRET_KEY_PREVIOUS", ""),
                    app.config.get(
                        "SECRET_KEY_PREVIOUS_SINCE", ""),
                    override=app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE",
                        False),
                    override_until=app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE_"
                        "UNTIL", ""),
                    previous_key_id=app.config.get(
                        "SECRET_KEY_PREVIOUS_ID",
                        store.DEFAULT_PREVIOUS_KEY_ID)),
            "key_id": app.config.get(
                "SECRET_KEY_ID", store.DEFAULT_KEY_ID),
            "previous_key_id": app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
        }

    def _issue_create_token():
        return store.issue_create_token(
            app.config["SECRET_KEY"], session["user_id"],
            epoch=_token_epoch(),
            key_id=app.config.get(
                "SECRET_KEY_ID", store.DEFAULT_KEY_ID))

    def _valid_create_token(token):
        return store.valid_create_token(
            app.config["SECRET_KEY"], session["user_id"], token,
            epoch=_token_epoch(), **_secret_ring_kwargs())

    def _stale_legit_create_token(raw):
        """True when the token was genuinely issued to this
        account but under an older password generation (or
        before epoch binding existed). Such a stale tab is
        legitimate use, not an attack: it creates without
        duplicate protection and never counts toward the
        invalid-token limit."""
        secret = app.config["SECRET_KEY"]
        user_id = session["user_id"]
        if store.valid_create_token(
                secret, user_id, raw,
                **_secret_ring_kwargs()):
            return True
        epoch = session.get("session_epoch", "")
        current = session.get("session_version", 0)
        if not isinstance(current, int):
            return False
        for version in range(current - 1,
                             max(-1, current - 11), -1):
            if store.valid_create_token(
                    secret, user_id, raw,
                    epoch=f"{epoch}:{version}",
                    **_secret_ring_kwargs()):
                return True
        return False

    def _resolve_create_token(raw):
        """(token, refused, unverified) for a submitted token.

        A missing token keeps the old fail-open behavior for
        cached forms. A valid token passes. A token that
        already created a dataset still passes, so replays
        survive a password change. A genuinely issued but
        stale token creates without protection and is flagged
        unverified so the landing page can say the form was
        out of date. Anything else present but invalid or
        unsigned is logged without its value and counted per
        account; past the limit the caller refuses plainly
        instead of creating."""
        if not raw:
            return "", False, False
        valid = _valid_create_token(raw)
        if valid:
            return valid, False, False
        if store.create_token_claimed(
                db_path, session["user_id"], raw):
            return raw, False, False
        if _stale_legit_create_token(raw):
            app.logger.info(
                "event=stale_epoch_create_token user_id=%s",
                session["user_id"])
            return "", False, True
        count = store.record_invalid_create_token(
            db_path, session["user_id"])
        app.logger.warning(
            "event=invalid_create_token user_id=%s count=%s",
            session["user_id"], count)
        return "", count > store.INVALID_CREATE_TOKEN_LIMIT, True

    # rule order is preserved exactly (track EW).
    ack_routes.register(app)

    @app.route("/digest")
    @login_required
    def weekly_digest():
        return render_template(
            "digest.html",
            digest=digest.weekly_digest(db_path, session["user_id"]),
        )

    @app.route("/alerts")
    @login_required
    def alerts():
        user_alerts = store.list_alerts(db_path, session["user_id"])
        datasets = store.list_datasets(db_path, session["user_id"])
        return render_template(
            "alerts.html",
            alerts=user_alerts,
            has_datasets=bool(datasets),
            first_dataset=datasets[0] if datasets else None,
        )

    @app.route("/alerts/<int:alert_id>/acknowledge", methods=["POST"])
    @login_required
    def alert_acknowledge(alert_id):
        if not store.acknowledge_alert(db_path, alert_id, session["user_id"]):
            abort(404)
        return redirect(url_for("alerts"))

    @app.route("/runs/<int:run_id>")
    @login_required
    def run_detail(run_id, new_share_url=None):
        run = store.get_run(db_path, run_id)
        if run is None:
            abort(404)
        dataset = store.get_dataset(db_path, run["dataset_id"])
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        previous = store.previous_run_summary(db_path, run["dataset_id"], run_id)
        return render_template(
            "run.html",
            run=run,
            dataset_name=dataset["name"],
            show_truncated=(run["violations_total"] > 200),
            new_share_url=new_share_url,
            diff=engine.run_diff(run, previous),
            verification_code=print_identity.verification_code(
                run["id"], run["score"], dataset["name"],
                run.get("contract_version_no"), run["created_at"]),
            is_sample=bool(dataset.get("is_sample")),
        )

    @app.route("/runs/<int:run_id>/export")
    @login_required
    def run_export(run_id):
        run = store.get_run(db_path, run_id)
        if run is None:
            abort(404)
        dataset = store.get_dataset(db_path, run["dataset_id"])
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)

        output = io.StringIO()
        writer = csv.writer(output)
        fields = (
            "row", "rule", "severity", "message", "value", "acknowledged",
        )
        writer.writerow([recurring._csv_safe(field) for field in fields])
        for v in run["violations"]:
            row = [
                "yes" if v.get("acknowledged") else ""
                if field == "acknowledged"
                else v.get(field, "")
                for field in fields
            ]
            writer.writerow([recurring._csv_safe(cell) for cell in row])
        if run["violations_truncated"]:
            writer.writerow(
                ["", "truncated", "", engine.truncation_notice(run), "", ""]
            )

        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="run-{run_id}-violations.csv"'
            },
        )

    @app.route("/api/datasets/<int:dataset_id>/runs")
    @login_required
    def api_dataset_runs(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        # One extra summary so the oldest listed run still gets its diff.
        summaries = store.run_summaries(db_path, dataset_id, limit=21)
        runs = []
        for index, summary in enumerate(summaries[:20]):
            previous = summaries[index + 1] if index + 1 < len(summaries) else None
            runs.append({
                "id": summary["id"],
                "filename": summary["filename"],
                "score": summary["score"],
                "errors": summary["errors"],
                "warnings": summary["warnings"],
                "acknowledged_warnings": summary.get(
                    "acknowledged_warnings", 0
                ),
                "acknowledgement_excess_warnings": summary.get(
                    "acknowledgement_excess_warnings", 0
                ),
                "acknowledgement_aggregate_excess_warnings": (
                    summary.get(
                        "acknowledgement_aggregate_excess_warnings", 0
                    )
                ),
                "acknowledgement_deviation_excess_warnings": (
                    summary.get(
                        "acknowledgement_deviation_excess_warnings", 0
                    )
                ),
                "acknowledgement_aggregate_deviation_excess_warnings": (
                    summary.get(
                        "acknowledgement_aggregate_deviation_excess_warnings",
                        0,
                    )
                ),
                # Precedence counts each excess warning once;
                # guard counts every guard that fired and does
                # not add up to the excess total.
                "acknowledgement_excess_reasons": summary.get(
                    "acknowledgement_excess_reasons", {}
                ),
                "acknowledgement_guard_reasons": summary.get(
                    "acknowledgement_guard_reasons", {}
                ),
                "total_rows": summary["total_rows"],
                "created_at": summary["created_at"],
                "contract_version_id": summary["contract_version_id"],
                "contract_version_no": summary["contract_version_no"],
                "duplicate_of_run_id": summary.get("duplicate_of_run_id"),
                "diff": engine.run_diff(summary, previous),
            })
        return jsonify(runs)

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
