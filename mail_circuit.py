"""Mail circuit breaker (track GK).

Extracted verbatim from mailer.py: the persisted breaker
(failure counting with decay, half-open probe claims,
operator reset). The CIRCUIT_* constants, shared guard
state, database path registration, and breaker
connection live in mail_guard_state.py (track IJ) and
are re-exported here. Probe admission lives in
mail_circuit_probe.py (track IU) and is re-exported
here. Outcome recording lives in
mail_circuit_outcome.py (track KR) and is
re-exported here. mailer re-exports every name here
so existing callers are unchanged. mail_circuit is
canonical for patching _circuit_conn and the
CIRCUIT_* constants for the resident state and
reset code; patch mail_circuit_probe for
probe-admission behavior and mail_circuit_outcome
for outcome-recording behavior.
"""

import datetime
import json
import logging
import sqlite3
import time

import timeutil
from mail_guard_state import (  # noqa: F401  (re-exported)
    CIRCUIT_DECAY_SECONDS,
    CIRCUIT_FAILURES,
    CIRCUIT_OPEN_SECONDS,
    CIRCUIT_PROBE_SECONDS,
    _circuit_conn,
    _guard,
    _guard_db_path,
    _guard_lock,
    set_db_path,
)
from mail_circuit_outcome import (  # noqa: F401  (re-exported)
    _record_outcome,
)
from mail_circuit_probe import (  # noqa: F401  (re-exported)
    _circuit_admit,
    _circuit_blocked,
    _circuit_state_persisted,
    _claim_probe_persisted,
    _release_probe,
)

logger = logging.getLogger("mailer")


def circuit_state():
    """Breaker state for the ops page (track CL).

    Returns {"open": bool, "resume": ISO UTC or None,
    "failures": int, "probe": bool,
    "probe_resume": ISO UTC or None}. Counts and times
    only, never
    recipients or provider details. Reads the persisted
    breaker first; the in-process mirror is the fallback
    when the database cannot be read.
    """
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                row = conn.execute(
                    "SELECT failures, open_until, "
                    "probe_until FROM mail_circuit "
                    "WHERE id = 1"
                ).fetchone()
                conn.commit()
            finally:
                conn.close()
            now = time.time()
            if row and row[1] > now:
                return {
                    "open": True,
                    "resume": datetime.datetime.fromtimestamp(
                        row[1],
                        datetime.timezone.utc).isoformat(),
                    "failures": row[0],
                    "probe": False, "probe_resume": None,
                }
            probe = bool(row and row[2] > now)
            return {
                "open": False, "resume": None,
                "failures": row[0] if row else 0,
                "probe": probe,
                "probe_resume": (
                    datetime.datetime.fromtimestamp(
                        row[2],
                        datetime.timezone.utc).isoformat()
                    if probe else None),
            }
    except sqlite3.Error:
        pass
    with _guard_lock:
        remaining = _guard["open_until"] - time.monotonic()
        probe_remaining = (
            _guard["probe_until"] - time.monotonic())
        failures = _guard["consecutive_failures"]
    if remaining > 0:
        return {
            "open": True,
            "resume": (
                timeutil.utc_now()
                + datetime.timedelta(
                    seconds=remaining)).isoformat(),
            "failures": failures,
            "probe": False, "probe_resume": None,
        }
    probe = probe_remaining > 0
    return {
        "open": False, "resume": None,
        "failures": failures, "probe": probe,
        "probe_resume": (
            (timeutil.utc_now()
             + datetime.timedelta(
                 seconds=probe_remaining)).isoformat()
            if probe else None),
    }


def reset_circuit(actor_user_id=None):
    """Operator reset of the mail breaker (track CL).

    Clears the persisted breaker and the in-process
    mirror so sending can resume once the provider
    problem is fixed, instead of waiting out the pause.
    The daily cap still stops volume, so a reset cannot
    run up a bill: failed attempts reserve cap allowance
    before the network call and are never refunded.
    Only an open breaker resets; a closed breaker's
    failure count decays on its own. Audited with the
    actor, whether the breaker was open, and the prior
    failure count and resume time, never any address
    or secret. Returns True when the breaker had been
    open.
    """
    state = circuit_state()
    # A running probe counts as open for reset: the
    # operator decision wins, and the late probe
    # outcome then belongs to a dead generation.
    was_open = state["open"] or state.get("probe")
    persisted = None
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if was_open:
                    # Only an open breaker resets. Clearing
                    # a closed breaker's failure count on
                    # demand would let repeated resets at
                    # four failures defeat the pause; the
                    # count decays on its own within the
                    # hour.
                    conn.execute(
                        "DELETE FROM mail_circuit "
                        "WHERE id = 1")
                # Same audit_log shape store.py writes;
                # the mailer owns its guard tables in the
                # app database, so the audit row lands in
                # the same transaction as the reset.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS audit_log ("
                    "id INTEGER PRIMARY KEY, "
                    "actor_user_id INTEGER, "
                    "workspace_id INTEGER, "
                    "dataset_id INTEGER, "
                    "event_type TEXT NOT NULL, "
                    "summary TEXT NOT NULL, "
                    "metadata_json TEXT NOT NULL, "
                    "created_at TEXT NOT NULL)")
                conn.execute(
                    "INSERT INTO audit_log (actor_user_id, "
                    "workspace_id, dataset_id, event_type, "
                    "summary, metadata_json, created_at) "
                    "VALUES (?, NULL, NULL, "
                    "'mail_circuit_reset', "
                    "'Operator reset the mail circuit "
                    "breaker', ?, ?)",
                    (actor_user_id,
                     json.dumps(
                         {"was_open": was_open,
                          "failures_before":
                              state["failures"],
                          "resume_before": state["resume"]},
                         sort_keys=True),
                     timeutil.utc_now().isoformat()))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except (sqlite3.Error, TypeError, ValueError) as exc:  # json.dumps inside try
        persisted = False
        logger.warning(
            "event=mail_circuit_reset_failed error_type=%s",
            type(exc).__name__)
    if was_open and persisted is not False:
        # Clear the mirror only after the reset and its
        # audit row commit, or when no database is
        # configured and the mirror is the only state.
        # If the transaction failed, the persisted
        # breaker is authoritative and still blocks.
        with _guard_lock:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
    logger.info(
        "event=mail_circuit_reset was_open=%s persisted=%s",
        was_open, persisted)
    return was_open
