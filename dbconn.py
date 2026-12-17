"""Single SQLite connection factory for every module.

Before this module, ten call sites opened connections directly and
only two applied the full per-connection settings. The support/pilot
connection had no busy timeout and no foreign-key enforcement, so a
support write racing the scheduler could fail instantly with
"database is locked" and referential checks silently did not run.

This module imports nothing from the application, so store, events,
pilot, mailer, monitor, and app can all use it without import cycles
(the reason events previously duplicated the pragma block).

WAL journal mode is a persistent property of the database file and
is set once in store.init_db; the three pragmas here are
per-connection and must be applied on every connect. busy_timeout
lets a writer wait out the scheduler instead of failing instantly
in the single-worker deployment.
"""

import sqlite3


def connect(db_path, rows=True, synchronous="NORMAL"):
    """Open a connection with the standard per-connection settings.

    rows=True (default) returns sqlite3.Row rows, matching store,
    events, and pilot. rows=False keeps plain tuple rows for callers
    that rely on tuple behavior (mailer, monitor, app health check),
    so their behavior is unchanged.

    synchronous defaults to NORMAL, matching store and events under
    WAL. Callers that previously ran with the SQLite default pass
    synchronous="FULL" so this refactor does not weaken their
    durability setting; unifying that is a separate decision.
    """
    if synchronous not in ("NORMAL", "FULL"):
        raise ValueError("synchronous must be NORMAL or FULL")
    conn = sqlite3.connect(db_path, timeout=5)
    if rows:
        conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = " + synchronous)
    return conn


def add_column_if_missing(conn, table, column, ddl):
    cols = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
