"""Mail guard state and circuit connection (track IJ).

Extracted verbatim from mail_circuit.py: the CIRCUIT_*
constants, the shared in-process guard dict and lock
(the daily caps in mail_caps.py mutate the same dict),
the app database path registration, and the persisted
breaker connection with its table setup. mail_circuit
re-exports every name here so existing callers are
unchanged, and resident breaker code resolves
_circuit_conn and the CIRCUIT_* constants through
mail_circuit globals, so patch those names on
mail_circuit for breaker behavior (mail_caps holds
its own imported _circuit_conn binding for the caps
path). The registered
database path itself lives here: set_db_path and
_guard_db_path are the leaf pair, and _circuit_conn
reads the path through this module.
"""

import os
import threading

import dbconn

CIRCUIT_FAILURES = 5
CIRCUIT_OPEN_SECONDS = 900
CIRCUIT_DECAY_SECONDS = 3600
# Half-open probe claim lifetime (track CP): a probe
# that never resolves releases after this long.
CIRCUIT_PROBE_SECONDS = 60

_guard_lock = threading.Lock()
_guard = {"day": None, "pools": {}, "recipients": {},
          "consecutive_failures": 0, "open_until": 0.0,
          "last_failure_at": 0.0, "probe_until": 0.0}
_db_path = None


def set_db_path(db_path):
    """Register the app database path (called by create_app).

    Mail cap and circuit state persist there by default, with no
    extra environment variable to forget in production.
    """
    global _db_path
    _db_path = str(db_path) if db_path else None


def _guard_db_path():
    path = _db_path or os.environ.get(
        "DATAWATCH_DB", "").strip() or None
    # An in-memory database is a fresh empty database per
    # connection, so persisted guards there would reset on
    # every check; treat it as unavailable.
    if path == ":memory:":
        return None
    return path


def _circuit_conn():

    db_path = _guard_db_path()
    if not db_path:
        return None
    conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mail_circuit ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "failures INTEGER NOT NULL DEFAULT 0, "
        "open_until REAL NOT NULL DEFAULT 0, "
        "last_failure_at REAL NOT NULL DEFAULT 0, "
        "probe_until REAL NOT NULL DEFAULT 0)")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(mail_circuit)")}
    if "last_failure_at" not in columns:
        # Pre-decay table (track CL). The existing row
        # gets 0, an unknown failure time, which decays
        # on the next failure instead of counting
        # forever.
        conn.execute(
            "ALTER TABLE mail_circuit ADD COLUMN "
            "last_failure_at REAL NOT NULL DEFAULT 0")
    if "probe_until" not in columns:
        # Pre-half-open table (track CP): no probe
        # claimed.
        conn.execute(
            "ALTER TABLE mail_circuit ADD COLUMN "
            "probe_until REAL NOT NULL DEFAULT 0")
    return conn
