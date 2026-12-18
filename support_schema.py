"""Support schema module (track JN).

Extracted verbatim from support_routes.py: the support table
schema and its migrations, opened through _connect. No behavior
change. support_routes re-exports _connect and
_canonical_connect identically so existing callers are unchanged.
Patch support_schema for the moved names; rebinding
support_routes._connect does not affect leaf-internal calls.
This module never imports support_routes.
"""

import dbconn


_canonical_connect = dbconn.connect


def _connect(db_path):
    conn = _canonical_connect(db_path, synchronous="FULL")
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
    # Beta terms acceptance (track DP): recorded per account
    # with version, time, and a hashed client address. New
    # web accounts are marked required; accounts that predate
    # the gate have no required row and are grandfathered.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_acceptances (
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL,
            accepted_at TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            terms_hash TEXT NOT NULL DEFAULT '',
            method TEXT NOT NULL DEFAULT '',
            ua_hash TEXT NOT NULL DEFAULT '', 
            PRIMARY KEY (user_id, version)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_acceptance_required (
            user_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            required_at TEXT NOT NULL
        )
        """
    )
    return conn
