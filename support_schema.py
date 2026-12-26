"""Support schema module (track JN).

Extracted verbatim from support_routes.py: the support table
schema and its migrations, opened through _connect. No behavior
change. support_routes re-exports _connect and
_canonical_connect identically so existing callers are unchanged.
Patch support_schema for the moved names; rebinding
support_routes._connect does not affect leaf-internal calls.
This module never imports support_routes. The beta acceptance
tables live in support_schema_beta (track RP); _connect calls
init_beta_tables through that module object at the exact
original position, so patch support_schema_beta for them.
The five support table creations live in
support_schema_tables (track SY); _connect calls
init_support_tables through that module object at the exact
original position, so patch support_schema_tables for them.
"""

import dbconn

import support_schema_beta
import support_schema_tables
from support_schema_beta import init_beta_tables  # noqa: F401
from support_schema_tables import init_support_tables  # noqa: F401


_canonical_connect = dbconn.connect


def _connect(db_path):
    conn = _canonical_connect(db_path, synchronous="FULL")
    support_schema_tables.init_support_tables(conn)
    draft_cols = [r[1] for r in conn.execute(
        "PRAGMA table_info(support_drafts)")]
    if "id" not in draft_cols:
        # BK-era table keyed by (operator, message, kind):
        # rebuild with a row id so versions can coexist.
        conn.execute(
            "ALTER TABLE support_drafts"
            " RENAME TO support_drafts_bk")
        conn.execute(
            """
            CREATE TABLE support_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                corrects_note_id INTEGER,
                created_at TEXT NOT NULL,
                discarded_at TEXT,
                source TEXT CHECK (source IS NULL OR
                    source IN ('main', 'discarded', 'older',
                    'preserve', 'other', 'also-discarded',
                    'also-older', 'also-preserve',
                    'also-other'))
            )
            """
        )
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " final, corrects_note_id, created_at)"
            " SELECT operator_user_id, message_id, kind, body,"
            " final, corrects_note_id, created_at"
            " FROM support_drafts_bk")
        conn.execute("DROP TABLE support_drafts_bk")
    # Track BG columns on databases created before them.
    for table, column, ddl in (
        ("support_messages", "closed_at", "TEXT"),
        ("support_replies", "final", "INTEGER NOT NULL DEFAULT 0"),
        ("support_notes", "author", "TEXT"),
        ("support_notes", "corrects_note_id", "INTEGER"),
        ("support_events", "detail", "TEXT"),
        ("support_replies", "was_final",
         "INTEGER NOT NULL DEFAULT 0"),
        ("support_drafts", "discarded_at", "TEXT"),
        ("support_drafts", "source", "TEXT"),
    ):
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(%s)" % table)]
        if column not in cols:
            conn.execute(
                "ALTER TABLE %s ADD COLUMN %s %s" % (table, column, ddl))
    # Track CG: databases created before the main-box
    # source code carry a CHECK list without it, which
    # would reject main-box parks. Rebuild once, keeping
    # every row; databases whose source column arrived by
    # ALTER have no CHECK and need nothing.
    row = conn.execute(
        "SELECT sql FROM sqlite_master"
        " WHERE type='table' AND name='support_drafts'"
    ).fetchone()
    if row and row[0] and "CHECK" in row[0] \
            and "'main'" not in row[0]:
        conn.execute(
            "ALTER TABLE support_drafts"
            " RENAME TO support_drafts_pre_cg")
        conn.execute(
            """
            CREATE TABLE support_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                corrects_note_id INTEGER,
                created_at TEXT NOT NULL,
                discarded_at TEXT,
                source TEXT CHECK (source IS NULL OR
                    source IN ('main', 'discarded', 'older',
                    'preserve', 'other', 'also-discarded',
                    'also-older', 'also-preserve',
                    'also-other'))
            )
            """)
        conn.execute(
            "INSERT INTO support_drafts"
            " (id, operator_user_id, message_id, kind, body,"
            " final, corrects_note_id, created_at,"
            " discarded_at, source)"
            " SELECT id, operator_user_id, message_id, kind,"
            " body, final, corrects_note_id, created_at,"
            " discarded_at, source"
            " FROM support_drafts_pre_cg")
        conn.execute("DROP TABLE support_drafts_pre_cg")
    # Fallback source counter (track CG): how often a
    # submitted source code was missing or not on the
    # allowlist and fell back to "other". One aggregate
    # row only: no draft text, no submitted code, and no
    # operator identity is stored.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS
            support_source_fallback_counter (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                total INTEGER NOT NULL DEFAULT 0,
                last_at TEXT
            )
        """)
    support_schema_beta.init_beta_tables(conn)
    return conn
