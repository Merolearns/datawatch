"""Persistent mail send reserve (track RR).

Extracted verbatim from mail_caps: the SQLite reserve in
the app database that keeps the daily send budget across
restarts and deploys.
mail_caps re-exports _persistent_reserve here, and mailer
re-exports it onward, so callers are unchanged.
Patch mail_reserve (not mail_caps) for the reserve body.
One seam is kept by design: RECIPIENT_DAILY_CAP stays in
mail_caps, where an existing suite patches it, so this
body reads it through the mail_caps module object at
call time; patching mail_caps.RECIPIENT_DAILY_CAP governs
the reserve exactly as before. The mail_caps import sits
after the function definition and must not be reordered:
mail_caps imports this leaf for the re-export, so a
top-level import here would be circular.
The logger name stays "mailer" so log lines are unchanged.
"""

import datetime
import logging
import sqlite3

import dbconn
from mail_circuit import _guard_db_path

logger = logging.getLogger("mailer")


def _persistent_reserve(pools, today, recipient=None):
    """Reserve in SQLite in the app database, so a restart or
    deploy cannot refill the daily budget. Returns True when
    reserved, False when capped, None when no database is
    configured or it cannot be used (caller falls back to the
    in-process counter, which still stops volume between
    restarts)."""
    db_path = _guard_db_path()
    if not db_path:
        return None
    try:

        conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mail_send_guard ("
                "day TEXT NOT NULL, pool TEXT NOT NULL, "
                "attempts INTEGER NOT NULL, "
                "PRIMARY KEY (day, pool))")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS "
                "mail_recipient_guard ("
                "day TEXT NOT NULL, recipient TEXT NOT NULL, "
                "attempts INTEGER NOT NULL, "
                "PRIMARY KEY (day, recipient))")
            for pool, cap in pools:
                row = conn.execute(
                    "SELECT attempts FROM mail_send_guard "
                    "WHERE day = ? AND pool = ?",
                    (today.isoformat(), pool)).fetchone()
                if (row[0] if row else 0) >= cap:
                    conn.rollback()
                    return False
            if recipient:
                row = conn.execute(
                    "SELECT attempts FROM mail_recipient_guard "
                    "WHERE day = ? AND recipient = ?",
                    (today.isoformat(), recipient)).fetchone()
                if (row[0] if row else 0) >= mail_caps.RECIPIENT_DAILY_CAP:
                    conn.rollback()
                    return False
            for pool, _cap in pools:
                conn.execute(
                    "INSERT INTO mail_send_guard (day, pool, attempts) "
                    "VALUES (?, ?, 1) ON CONFLICT(day, pool) "
                    "DO UPDATE SET attempts = attempts + 1",
                    (today.isoformat(), pool))
            if recipient:
                conn.execute(
                    "INSERT INTO mail_recipient_guard "
                    "(day, recipient, attempts) "
                    "VALUES (?, ?, 1) "
                    "ON CONFLICT(day, recipient) "
                    "DO UPDATE SET attempts = attempts + 1",
                    (today.isoformat(), recipient))
            cutoff = (
                today - datetime.timedelta(days=7)).isoformat()
            conn.execute(
                "DELETE FROM mail_send_guard WHERE day < ?",
                (cutoff,))
            conn.execute(
                "DELETE FROM mail_recipient_guard WHERE day < ?",
                (cutoff,))
            conn.commit()
            return True
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=mail_guard_persist_failed error_type=%s",
            type(exc).__name__)
        return None


import mail_caps  # noqa: E402  (call-time seam; see docstring)
