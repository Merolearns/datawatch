"""Webhook signing purge run record (track IH).

Extracted verbatim from signing_purge.py: the purge
meta table, the progress and completion recorders,
the purge batch and retry constants, and the shared
_signing_moment helper they need. signing_purge re-exports every name here so
existing callers are unchanged, and imports
_signing_moment and the constants back for the purge
loop and status read, which keeps the dependency
one-way. The ownership claim recorder lives in
signing_purge_claim.py (track TR) and is re-exported
here; patch the claim body there. Patch target for
the remaining recorders and for
SIGNING_PURGE_INTERRUPTED_SECONDS as read by the
ownership claim is this module, not signing_purge;
the claim resolves that constant through this module
object at call time. The purge loop still reads
SIGNING_PURGE_BATCH from signing_purge globals.
Leaf dependencies only: dbconn, timeutil,
signing_purge_claim, and the standard library.
"""

from datetime import datetime, timezone

import dbconn
import timeutil

_add_column_if_missing = dbconn.add_column_if_missing



def _signing_moment(now):
    if now is None:
        return timeutil.utc_now()
    if isinstance(now, str):
        parsed = datetime.fromisoformat(now)
    else:
        parsed = now
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ensure_signing_purge_meta(conn):
    # Last daily purge run (track DJ) plus the
    # in-flight run record (track DL), created
    # lazily so databases from before these tracks
    # gain it on first purge or ops read.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS"
        " signing_overlap_purge_meta ("
        " id INTEGER PRIMARY KEY CHECK (id = 1),"
        " last_run_at TEXT,"
        " last_count INTEGER NOT NULL DEFAULT 0,"
        " run_started_at TEXT,"
        " run_batches INTEGER NOT NULL DEFAULT 0,"
        " run_purged INTEGER NOT NULL DEFAULT 0,"
        " run_retries INTEGER NOT NULL DEFAULT 0,"
        " run_token TEXT, run_progress_at TEXT,"
        " run_reset_date TEXT,"
        " last_interrupted_at TEXT,"
        " last_interrupted_purged INTEGER)")
    for column, ddl in (
            ("run_started_at", "TEXT"),
            ("run_batches",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_purged",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_retries",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_token", "TEXT"),
            ("run_progress_at", "TEXT"),
            ("run_reset_date", "TEXT"),
            ("last_interrupted_at", "TEXT"),
            ("last_interrupted_purged", "INTEGER")):
        _add_column_if_missing(
            conn, "signing_overlap_purge_meta",
            column, ddl)


# Track TR: the ownership claim recorder lives in
# signing_purge_claim.py and is re-exported here
# so existing callers are unchanged; the leaf
# resolves _ensure_signing_purge_meta,
# _signing_moment, and
# SIGNING_PURGE_INTERRUPTED_SECONDS through this
# module object at call time.
from signing_purge_claim import (  # noqa: F401
    _record_signing_purge_start,
)


def _record_signing_purge_progress(conn, token,
                                   batches, purged,
                                   moment):
    # Written inside the batch transaction (track
    # DL), so progress commits atomically with the
    # batch it counts and a rolled-back batch is
    # never claimed. The heartbeat moves with it,
    # so interrupted means no progress, not merely
    # a long run (track DL review). Only the
    # owning token may write.
    cur = conn.execute(
        "UPDATE signing_overlap_purge_meta SET"
        " run_batches = ?, run_purged = ?,"
        " run_progress_at = ?"
        " WHERE id = 1 AND run_token = ?",
        (batches, purged, moment.isoformat(), token))
    if not cur.rowcount:
        raise RuntimeError(
            "signing purge ownership lost")


def _record_signing_purge_run(conn, moment, count,
                              token=None):
    _ensure_signing_purge_meta(conn)
    cur = conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at)"
        " VALUES (1, ?, ?, NULL, 0, 0, 0, NULL, NULL)"
        " ON CONFLICT(id) DO UPDATE SET"
        " last_run_at = excluded.last_run_at,"
        " last_count = excluded.last_count,"
        " run_started_at = NULL, run_batches = 0,"
        " run_purged = 0, run_retries = 0,"
        " run_token = NULL, run_progress_at = NULL"
        + (" WHERE signing_overlap_purge_meta"
           ".run_token = ?" if token else ""),
        (moment.isoformat(), count)
        + ((token,) if token else ()))
    if token and not cur.rowcount:
        raise RuntimeError(
            "signing purge ownership lost")

SIGNING_PURGE_BATCH = 100
# A purge normally finishes in seconds. A started
# run with no batch progress for ten minutes was
# interrupted, not merely slow (track DL).
SIGNING_PURGE_INTERRUPTED_SECONDS = 600
# Hourly retries of an interrupted purge stop
# after three, so a purge that crashes every time
# cannot spin forever; the next daily run starts
# fresh (track DL).
SIGNING_PURGE_MAX_RETRIES = 3
