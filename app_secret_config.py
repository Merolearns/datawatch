"""Previous-secret startup configuration for the app factory.

Moved out of app.py (track NC): reading the rotation
environment variables, validating the key ids, running the
retirement guard, and recording the first sighting of a
previous secret all happen here, called once by create_app.
Patch target: patch names on app_secret_config, not on app;
app re-exports configure_secret_rotation for existing callers.
"""

import os
import sqlite3

import store


def configure_secret_rotation(app, secret, db_path):
    """Apply the previous-secret configuration to the app.

    Sets the key id, date, and override config values from
    the environment, raises RuntimeError with a
    plain operator message when the key configuration or the
    retirement guard refuses startup, and records the first
    sighting of a configured previous secret. The current
    secret is only used for the key configuration check.
    """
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
