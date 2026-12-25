"""Track RP pins: the beta acceptance tables moved from
support_schema.py into the support_schema_beta leaf as
init_beta_tables, called by support_schema._connect through
the leaf module object at the exact original position. These
pins prove the re-export identity, the leaf isolation, the
table shapes and creation order, idempotency, and the patch
target. Written fresh for track RP.
"""

import pickle
import subprocess
import sys

import support_schema
import support_schema_beta


def test_reexport_identity():
    assert support_schema.init_beta_tables is \
        support_schema_beta.init_beta_tables


def test_module_home():
    assert support_schema_beta.init_beta_tables.__module__ == \
        "support_schema_beta"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import support_schema_beta; "
        "assert 'support_schema' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(support_schema_beta.init_beta_tables)
    assert pickle.loads(blob) is \
        support_schema_beta.init_beta_tables


def _beta_columns(conn, table):
    return [r[1] for r in conn.execute(
        "PRAGMA table_info(%s)" % table)]


def test_connect_creates_beta_tables_with_columns(tmp_path):
    db = str(tmp_path / "fresh.db")
    with support_schema._connect(db) as conn:
        assert _beta_columns(conn, "beta_acceptances") == [
            "user_id", "username", "version", "accepted_at",
            "ip_hash", "terms_hash", "method", "ua_hash"]
        assert _beta_columns(conn, "beta_acceptance_required") == [
            "user_id", "username", "required_at"]


def test_creation_order_beta_tables_last(tmp_path):
    db = str(tmp_path / "order.db")
    with support_schema._connect(db) as conn:
        rows = dict(conn.execute(
            "SELECT name, rowid FROM sqlite_master"
            " WHERE type='table'").fetchall())
    assert rows["beta_acceptances"] > \
        rows["support_source_fallback_counter"]
    assert rows["beta_acceptance_required"] > \
        rows["beta_acceptances"]


def test_round_trip_rows(tmp_path):
    db = str(tmp_path / "rows.db")
    with support_schema._connect(db) as conn:
        conn.execute(
            "INSERT INTO beta_acceptances"
            " (user_id, username, version, accepted_at, ip_hash,"
            " terms_hash, method, ua_hash)"
            " VALUES (7, 'pilot_user', 2, '2026-12-24T00:00:00Z',"
            " 'hash-ip', 'hash-terms', 'web', 'hash-ua')")
        conn.execute(
            "INSERT INTO beta_acceptance_required"
            " (user_id, username, required_at)"
            " VALUES (8, 'new_user', '2026-12-24T00:00:00Z')")
        got = [tuple(r) for r in conn.execute(
            "SELECT user_id, username, version, ip_hash"
            " FROM beta_acceptances").fetchall()]
        req = [tuple(r) for r in conn.execute(
            "SELECT user_id, username FROM beta_acceptance_required"
        ).fetchall()]
    assert got == [(7, "pilot_user", 2, "hash-ip")]
    assert req == [(8, "new_user")]


def test_idempotent_reconnect_and_reinit(tmp_path):
    db = str(tmp_path / "again.db")
    with support_schema._connect(db) as conn:
        conn.execute(
            "INSERT INTO beta_acceptance_required"
            " (user_id, username, required_at)"
            " VALUES (9, 'kept', '2026-12-24T00:00:00Z')")
    with support_schema._connect(db) as conn:
        support_schema_beta.init_beta_tables(conn)
        support_schema_beta.init_beta_tables(conn)
        rows = [tuple(r) for r in conn.execute(
            "SELECT username FROM beta_acceptance_required"
            " WHERE user_id = 9").fetchall()]
    assert rows == [("kept",)]


def test_leaf_patch_governs_connect(tmp_path, monkeypatch):
    seen = []

    def recorder(conn):
        seen.append(conn)

    monkeypatch.setattr(
        support_schema_beta, "init_beta_tables", recorder)
    db = str(tmp_path / "patched.db")
    conn = support_schema._connect(db)
    try:
        assert len(seen) == 1 and seen[0] is conn
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        assert "beta_acceptances" not in tables
    finally:
        conn.close()


def test_reexport_patch_does_not_govern_connect(
        tmp_path, monkeypatch):
    def raiser(conn):
        raise AssertionError("re-export binding must not govern")

    monkeypatch.setattr(
        support_schema, "init_beta_tables", raiser)
    db = str(tmp_path / "unpatched.db")
    with support_schema._connect(db) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
    assert "beta_acceptances" in tables
    assert "beta_acceptance_required" in tables
