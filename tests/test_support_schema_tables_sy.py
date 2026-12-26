"""Track SY pins: the five support table creations moved from
support_schema.py into the support_schema_tables leaf as
init_support_tables, called by support_schema._connect through
the leaf module object at the exact original position. These
pins prove the re-export identity, the module home, the leaf
isolation, the pickle path, both patch directions, and that a
fresh database schema is byte-identical to the pre-move schema.
"""

import pickle
import subprocess
import sys

import support_schema
import support_schema_tables


GOLDEN_SCHEMA = [
    ("table", "beta_acceptance_required",
     "CREATE TABLE beta_acceptance_required (\n"
     "            user_id INTEGER PRIMARY KEY,\n"
     "            username TEXT NOT NULL DEFAULT '',\n"
     "            required_at TEXT NOT NULL\n"
     "        )"),
    ("table", "beta_acceptances",
     "CREATE TABLE beta_acceptances (\n"
     "            user_id INTEGER NOT NULL,\n"
     "            username TEXT NOT NULL DEFAULT '',\n"
     "            version INTEGER NOT NULL,\n"
     "            accepted_at TEXT NOT NULL,\n"
     "            ip_hash TEXT NOT NULL,\n"
     "            terms_hash TEXT NOT NULL DEFAULT '',\n"
     "            method TEXT NOT NULL DEFAULT '',\n"
     "            ua_hash TEXT NOT NULL DEFAULT '', \n"
     "            PRIMARY KEY (user_id, version)\n"
     "        )"),
    ("table", "support_drafts",
     "CREATE TABLE support_drafts (\n"
     "            id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
     "            operator_user_id INTEGER NOT NULL,\n"
     "            message_id INTEGER NOT NULL,\n"
     "            kind TEXT NOT NULL,\n"
     "            body TEXT NOT NULL,\n"
     "            final INTEGER NOT NULL DEFAULT 0,\n"
     "            corrects_note_id INTEGER,\n"
     "            created_at TEXT NOT NULL,\n"
     "            discarded_at TEXT,\n"
     "            source TEXT CHECK (source IS NULL OR source IN\n"
     "                ('main', 'discarded', 'older', 'preserve',\n"
     "                 'other', 'also-discarded', 'also-older',\n"
     "                 'also-preserve', 'also-other'))\n"
     "        )"),
    ("table", "support_events",
     "CREATE TABLE support_events (\n"
     "            id INTEGER PRIMARY KEY,\n"
     "            message_id INTEGER NOT NULL,\n"
     "            event TEXT NOT NULL,\n"
     "            actor TEXT,\n"
     "            detail TEXT,\n"
     "            created_at TEXT NOT NULL\n"
     "        )"),
    ("table", "support_messages",
     "CREATE TABLE support_messages (\n"
     "            id INTEGER PRIMARY KEY,\n"
     "            user_id INTEGER NOT NULL,\n"
     "            subject TEXT NOT NULL,\n"
     "            body TEXT NOT NULL,\n"
     "            created_at TEXT NOT NULL,\n"
     "            handled_at TEXT,\n"
     "            closed_at TEXT\n"
     "        )"),
    ("table", "support_notes",
     "CREATE TABLE support_notes (\n"
     "            id INTEGER PRIMARY KEY,\n"
     "            message_id INTEGER NOT NULL,\n"
     "            author TEXT,\n"
     "            body TEXT NOT NULL,\n"
     "            created_at TEXT NOT NULL,\n"
     "            corrects_note_id INTEGER\n"
     "        )"),
    ("table", "support_replies",
     "CREATE TABLE support_replies (\n"
     "            id INTEGER PRIMARY KEY,\n"
     "            message_id INTEGER NOT NULL,\n"
     "            author TEXT NOT NULL,\n"
     "            body TEXT NOT NULL,\n"
     "            created_at TEXT NOT NULL,\n"
     "            final INTEGER NOT NULL DEFAULT 0,\n"
     "            was_final INTEGER NOT NULL DEFAULT 0\n"
     "        )"),
    ("table", "support_source_fallback_counter",
     "CREATE TABLE support_source_fallback_counter (\n"
     "                id INTEGER PRIMARY KEY CHECK (id = 1),\n"
     "                total INTEGER NOT NULL DEFAULT 0,\n"
     "                last_at TEXT\n"
     "            )"),
]


def _schema_dump(db_path):
    with support_schema._connect(db_path) as conn:
        rows = conn.execute(
            "SELECT type, name, sql FROM sqlite_master"
            " WHERE name NOT LIKE 'sqlite_%'"
            " ORDER BY type, name").fetchall()
    return [tuple(r) for r in rows]


def test_reexport_identity():
    assert support_schema.init_support_tables is \
        support_schema_tables.init_support_tables


def test_module_home():
    assert support_schema_tables.init_support_tables.__module__ == \
        "support_schema_tables"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import support_schema_tables; "
        "assert 'support_schema' not in sys.modules; "
        "assert 'support_routes' not in sys.modules; "
        "print('ok')")
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        support_schema_tables.init_support_tables, protocol=2)
    assert pickle.loads(blob) is \
        support_schema_tables.init_support_tables


def test_pickle_via_resident_reference():
    blob = pickle.dumps(support_schema.init_support_tables, protocol=2)
    assert pickle.loads(blob) is \
        support_schema_tables.init_support_tables


def test_fresh_schema_byte_identical(tmp_path):
    db = str(tmp_path / "fresh.db")
    assert _schema_dump(db) == GOLDEN_SCHEMA


def test_five_tables_created_by_leaf(tmp_path):
    db = str(tmp_path / "leaf.db")
    conn = support_schema._canonical_connect(db)
    try:
        support_schema_tables.init_support_tables(conn)
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert {"support_messages", "support_replies", "support_notes",
            "support_events", "support_drafts"} <= names
    # The leaf alone creates none of the resident tables.
    assert "support_source_fallback_counter" not in names
    assert "beta_acceptances" not in names


def test_round_trip_insert_select(tmp_path):
    db = str(tmp_path / "rt.db")
    with support_schema._connect(db) as conn:
        conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (1, 's', 'b', '2026-01-01T00:00:00Z')")
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at, source)"
            " VALUES (2, 1, 'reply', 'draft',"
            " '2026-01-01T00:00:00Z', 'main')")
        conn.commit()
        assert conn.execute(
            "SELECT subject FROM support_messages").fetchone()[0] == "s"
        assert conn.execute(
            "SELECT source FROM support_drafts").fetchone()[0] == "main"


def test_source_check_rejects_unknown_code(tmp_path):
    import sqlite3
    db = str(tmp_path / "chk.db")
    with support_schema._connect(db) as conn:
        try:
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at, source)"
                " VALUES (2, 1, 'reply', 'draft',"
                " '2026-01-01T00:00:00Z', 'bogus')")
            raised = False
        except sqlite3.IntegrityError:
            raised = True
    assert raised


def test_leaf_patch_governs_connect(tmp_path, monkeypatch):
    real = support_schema_tables.init_support_tables
    calls = []

    def recording(conn):
        calls.append(conn)
        return real(conn)

    monkeypatch.setattr(
        support_schema_tables, "init_support_tables", recording)
    db = str(tmp_path / "patched.db")
    with support_schema._connect(db) as conn:
        assert len(calls) == 1
        assert calls[0] is conn
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "support_messages" in names


def test_resident_reexport_patch_does_not_govern(tmp_path, monkeypatch):
    monkeypatch.setattr(
        support_schema, "init_support_tables",
        lambda conn: (_ for _ in ()).throw(AssertionError("used")))
    db = str(tmp_path / "unpatched.db")
    assert _schema_dump(db) == GOLDEN_SCHEMA


def test_bk_era_rebuild_still_fires(tmp_path):
    import sqlite3
    db = str(tmp_path / "bk.db")
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE support_drafts ("
        " operator_user_id INTEGER NOT NULL,"
        " message_id INTEGER NOT NULL,"
        " kind TEXT NOT NULL,"
        " body TEXT NOT NULL,"
        " final INTEGER NOT NULL DEFAULT 0,"
        " corrects_note_id INTEGER,"
        " created_at TEXT NOT NULL,"
        " PRIMARY KEY (operator_user_id, message_id, kind))")
    raw.execute(
        "INSERT INTO support_drafts VALUES"
        " (2, 1, 'reply', 'old words', 0, NULL,"
        " '2026-01-01T00:00:00Z')")
    raw.commit()
    raw.close()
    with support_schema._connect(db) as conn:
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(support_drafts)")]
        assert "id" in cols
        row = conn.execute(
            "SELECT body FROM support_drafts").fetchone()
        assert row[0] == "old words"
