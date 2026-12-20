"""Track MQ pins: account export user-level sections in a leaf.

The audit log, support, and beta acceptance sections moved
verbatim from account_export_sections.py into
account_export_user_sections.py. account_export_sections
re-exports every moved name identically, and account_export
re-exports them through it, so callers are unchanged; patch the
helpers in account_export_user_sections.
"""

import pickle
import sqlite3
import subprocess
import sys

import account_export
import account_export_sections
import account_export_user_sections
import store

MOVED_NAMES = [
    "_export_audit_log", "_export_support",
    "_export_beta_acceptances",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def _account(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    return db, user_id, dataset_id


def _ranged(column):
    return "", []


def _offset_of(name):
    return 0


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 3
    for name in MOVED_NAMES:
        leaf = getattr(account_export_user_sections, name)
        assert getattr(account_export_sections, name) is leaf, name
        assert getattr(account_export, name) is leaf, name
    assert store.export_account is account_export.export_account


def test_leaf_imports_without_sections_or_store():
    code = (
        "import account_export_user_sections, sys; "
        "assert 'account_export_sections' not in sys.modules; "
        "assert 'account_export' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_audit_log_round_trip_filters_to_numeric_metadata(tmp_path):
    db, user_id, dataset_id = _account(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO audit_log"
            " (actor_user_id, workspace_id, dataset_id, event_type,"
            "  summary, metadata_json, created_at)"
            " VALUES (?, NULL, ?, 'dataset.checked', 'checked',"
            "  '{\"rows\": 7, \"note\": \"secret text\","
            "   \"ok\": true, \"missing\": null}',"
            "  '2026-01-02T00:00:00+00:00')",
            (user_id, dataset_id))
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        audit_log, audit_total = (
            account_export_user_sections._export_audit_log(
                conn, user_id, _ranged, _offset_of))
    assert audit_total >= 1
    newest = audit_log[0]
    assert newest["event_type"] == "dataset.checked"
    assert newest["metadata"] == {
        "rows": 7, "ok": True, "missing": None}
    assert "metadata_json" not in newest


def test_support_and_beta_round_trip(tmp_path):
    db, user_id, dataset_id = _account(tmp_path)
    exported = store.export_account(db, user_id)
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        (support_messages, support_total,
         support_replies, reply_total) = (
            account_export_user_sections._export_support(
                conn, user_id, _ranged, _offset_of))
        beta_rows, beta_status = (
            account_export_user_sections._export_beta_acceptances(
                conn, user_id, "owner"))
        other_rows, other_status = (
            account_export_user_sections._export_beta_acceptances(
                conn, user_id, "someone_else"))
    assert support_messages == exported["support_messages"]
    assert support_total == exported["support_messages_total"] == 0
    assert support_replies == exported["support_replies"]
    assert reply_total == exported["support_replies_total"] == 0
    assert beta_rows == exported["beta_acceptances"]
    assert len(beta_rows) == 1
    assert beta_rows[0]["version"] == 2
    assert beta_status == exported["beta_acceptances_status"]
    assert beta_status == "recorded"
    # Username-bound: a reused account id exports nothing of
    # the old account under a different username.
    assert other_rows == []
    assert other_status == "none_recorded"
    # Preserved quirk: an unscoped export names the last
    # included dataset.
    assert exported["export_dataset_id"] == dataset_id


def test_support_round_trip_populated(tmp_path):
    db, user_id, dataset_id = _account(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS support_messages"
            " (id INTEGER PRIMARY KEY, user_id INTEGER,"
            "  subject TEXT, body TEXT, created_at TEXT,"
            "  handled_at TEXT, closed_at TEXT)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS support_replies"
            " (id INTEGER PRIMARY KEY, message_id INTEGER,"
            "  author TEXT, body TEXT, created_at TEXT,"
            "  final INTEGER, was_final INTEGER)")
        conn.execute(
            "INSERT INTO support_messages"
            " (id, user_id, subject, body, created_at,"
            "  handled_at, closed_at)"
            " VALUES (1, ?, 'help', 'my own words',"
            "  '2026-01-03T00:00:00+00:00', NULL, NULL)",
            (user_id,))
        conn.execute(
            "INSERT INTO support_replies"
            " (id, message_id, author, body, created_at,"
            "  final, was_final)"
            " VALUES (1, 1, 'operator', 'reply body',"
            "  '2026-01-04T00:00:00+00:00', 0, 0)")
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        (support_messages, support_total,
         support_replies, reply_total) = (
            account_export_user_sections._export_support(
                conn, user_id, _ranged, _offset_of))
    assert support_total == 1
    assert support_messages[0]["subject"] == "help"
    assert support_messages[0]["body"] == "my own words"
    assert reply_total == 1
    assert support_replies[0]["message_subject"] == "help"
    assert support_replies[0]["body"] == "reply body"


def test_pickle_by_leaf_path_and_old_path_resolves():
    for name in MOVED_NAMES:
        leaf = getattr(account_export_user_sections, name)
        assert pickle.loads(pickle.dumps(leaf)) is leaf
        old_path = (
            f"caccount_export_sections\n{name}\n.").encode()
        assert pickle.loads(old_path) is leaf
