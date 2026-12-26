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
re-exported here. The operator reset lives in
mail_circuit_reset.py (track TK) and is re-exported
here; the leaf resolves circuit_state and
_circuit_conn through this module object at call
time. mailer re-exports every name here
so existing callers are unchanged. mail_circuit is
canonical for patching _circuit_conn and the
CIRCUIT_* constants for the resident state and
reset code; patch mail_circuit_probe for
probe-admission behavior, mail_circuit_outcome
for outcome-recording behavior, and
mail_circuit_reset for the reset body.
"""

import datetime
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
from mail_circuit_reset import (  # noqa: F401  (re-exported)
    reset_circuit,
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
