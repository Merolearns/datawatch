"""Webhook signing purge run record (track IH).

Extracted verbatim from signing_purge.py: the purge
meta table, the ownership claim and progress and
completion recorders, the purge batch and retry
constants, and the shared _signing_moment helper they
need. signing_purge re-exports every name here so
existing callers are unchanged, and imports
_signing_moment and the constants back for the purge
loop and status read, which keeps the dependency
one-way. Patch target for the recorders and for
SIGNING_PURGE_INTERRUPTED_SECONDS as read by the
ownership claim is this module, not signing_purge;
the purge loop still reads SIGNING_PURGE_BATCH from
signing_purge globals. Leaf dependencies only: dbconn,
timeutil, and the standard library.
"""

import secrets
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


def _record_signing_purge_start(conn, moment, retry):
    # Persisted in its own transaction before any
    # batch work (track DL), so a crash after some
    # batches commit still leaves a partial record
    # instead of looking like the purge never ran.
    # The start is an ownership claim (track DL
    # review): a run whose heartbeat is fresh owns
    # the record, and a second purge (daily, retry,
    # another replica, a restart) refuses instead
    # of overwriting its counters. Only the owning
    # token may write progress or completion. A
    # retry increments the retry count atomically
    # in this claim, before any batch work, and
    # keeps the cumulative batches/purged of the
    # logical run. A fresh run resets retries only
    # once per scheduled date, so a restart or a
    # repeated daily fire cannot reset the bound.
    # Returns (token, base_batches, base_purged),
    # or None when another run owns the record.
    _ensure_signing_purge_meta(conn)
    row = conn.execute(
        "SELECT * FROM signing_overlap_purge_meta"
        " WHERE id = 1").fetchone()
    row = dict(row) if row is not None else {}
    if row.get("run_started_at"):
        heartbeat = row.get("run_progress_at") \
            or row["run_started_at"]
        try:
            age = (moment - _signing_moment(
                heartbeat)).total_seconds()
        except (TypeError, ValueError):
            age = None
        if age is not None and age <= \
                SIGNING_PURGE_INTERRUPTED_SECONDS:
            return None
    today = moment.date().isoformat()
    if retry:
        retries = (row.get("run_retries") or 0) + 1
        base_batches = row.get("run_batches") or 0
        base_purged = row.get("run_purged") or 0
        reset_date = row.get("run_reset_date")
        interrupted_at = row.get("run_started_at")
        interrupted_purged = base_purged
    else:
        retries = (0 if row.get("run_reset_date")
                   != today
                   else row.get("run_retries") or 0)
        base_batches = 0
        base_purged = 0
        reset_date = today
        interrupted_at = row.get(
            "last_interrupted_at")
        interrupted_purged = row.get(
            "last_interrupted_purged")
    token = secrets.token_hex(8)
    conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at,"
        "  run_reset_date, last_interrupted_at,"
        "  last_interrupted_purged)"
        " VALUES (1, '', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " run_started_at = excluded.run_started_at,"
        " run_batches = excluded.run_batches,"
        " run_purged = excluded.run_purged,"
        " run_retries = excluded.run_retries,"
        " run_token = excluded.run_token,"
        " run_progress_at = excluded.run_progress_at,"
        " run_reset_date = excluded.run_reset_date,"
        " last_interrupted_at ="
        "  excluded.last_interrupted_at,"
        " last_interrupted_purged ="
        "  excluded.last_interrupted_purged",
        (moment.isoformat(), base_batches,
         base_purged, retries, token,
         moment.isoformat(), reset_date,
         interrupted_at, interrupted_purged))
    return token, base_batches, base_purged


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
