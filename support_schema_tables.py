"""Support table creation leaf (track SY).

Extracted verbatim from support_schema.py: the five support
table creations (support_messages, support_replies,
support_notes, support_events, support_drafts) that open
_connect. No behavior change: the SQL statements are
byte-identical, including the source CHECK list. The BK drafts
rebuild, the BG column loop, the CG source-CHECK rebuild, the
fallback counter, and the beta acceptance tables stay in
support_schema; _connect calls init_support_tables through
this module object at the exact original position, so patch
support_schema_tables for the table creations. This module
imports nothing from the app.
"""


def init_support_tables(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_messages (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            handled_at TEXT,
            closed_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_replies (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            author TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            final INTEGER NOT NULL DEFAULT 0,
            was_final INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    # Internal operator notes: admin surfaces only, never shown
    # to the user and never part of the account export.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_notes (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            author TEXT,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            corrects_note_id INTEGER
        )
        """
    )
    # Close and reopen history (track BH): the final flag is
    # cleared on reopen so a second final can close again, and
    # this table keeps the record of each close and reopen.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_events (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            actor TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    # Unsent operator text parked from the stale-thread
    # warning (track BK): server-side, so going back to
    # re-read never loses the words. Track BL keeps several
    # versions per operator, thread, and kind, so two tabs
    # parking different text no longer overwrite each other.
    # Redacted before storage like every support write; never
    # shown to the user or exported. AUTOINCREMENT so a
    # deleted version id is never reused by a later draft
    # that a stale form could then clear by mistake.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operator_user_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            body TEXT NOT NULL,
            final INTEGER NOT NULL DEFAULT 0,
            corrects_note_id INTEGER,
            created_at TEXT NOT NULL,
            discarded_at TEXT,
            source TEXT CHECK (source IS NULL OR source IN
                ('main', 'discarded', 'older', 'preserve',
                 'other', 'also-discarded', 'also-older',
                 'also-preserve', 'also-other'))
        )
        """
    )
