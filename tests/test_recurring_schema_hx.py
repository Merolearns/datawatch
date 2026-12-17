"""Track HX: recurring schema initialization extracted from store_init.

recurring_schema owns the recurring-delivery tables, the source
fetch header constants, and the host-binding migration. store_init
and store re-export every moved name identically, so callers are
unchanged. Patch recurring_schema for internal calls.
"""

import subprocess
import sys

import dbconn
import recurring_schema
import store
import store_init

MOVED = (
    "_init_recurring",
    "SOURCE_HEADER_NAMES",
    "SOURCE_HEADER_VALUE_MAX",
    "_init_fetch_auth",
)


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(recurring_schema, name) is getattr(store_init, name), name
        assert getattr(recurring_schema, name) is getattr(store, name), name
    assert recurring_schema.SOURCE_HEADER_NAMES == ("Authorization", "X-API-Key")
    assert recurring_schema.SOURCE_HEADER_VALUE_MAX == 4096


def test_leaf_imports_without_store_init_or_store():
    code = (
        "import sys; import recurring_schema; "
        "assert 'store_init' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_init_recurring_round_trip(tmp_path):
    db_path = str(tmp_path / "hx.db")
    store.init_db(db_path)
    store.init_db(db_path)
    with dbconn.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    for table in (
        "ingest_idempotency",
        "builder_create_tokens",
        "api_keys",
        "share_links",
        "webhook_signing_secrets",
        "dataset_settings",
    ):
        assert table in tables


def test_init_fetch_auth_binds_legacy_header_host(tmp_path):
    db_path = str(tmp_path / "hx.db")
    store.init_db(db_path)
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO dataset_settings"
            " (dataset_id, source_url, updated_at) VALUES (1, ?, 'now')",
            ("https://files.example.com/feed.csv",),
        )
        recurring_schema._init_fetch_auth(conn)
        conn.execute(
            "UPDATE dataset_settings SET source_header_name = 'X-API-Key',"
            " source_header_value = 'secret' WHERE dataset_id = 1"
        )
        recurring_schema._init_fetch_auth(conn)
        row = conn.execute(
            "SELECT source_header_host FROM dataset_settings"
            " WHERE dataset_id = 1"
        ).fetchone()
    assert row[0] == "files.example.com"
