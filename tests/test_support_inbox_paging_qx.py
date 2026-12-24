"""Track QX pins: support inbox paging tokens live in the leaf.

The cursor and snapshot helpers moved from support_inbox_core.py
into support_inbox_paging.py. support_inbox_core re-exports every
moved name identically, and support_inbox and support_routes keep
re-exporting them onward, so existing callers are unchanged.
"""

import pickle
import sqlite3
import subprocess
import sys

import pytest
from flask import Flask

import support_inbox
import support_inbox_core
import support_inbox_paging
import support_routes

MOVED = (
    "_cursor_arg",
    "_parse_cursor",
    "_parse_snapshot",
    "_make_snapshot",
    "_snapshot_arg",
)


@pytest.fixture()
def app_ctx():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "qx-pin-secret"
    with app.app_context():
        yield app


def test_reexport_identity_chain():
    for name in MOVED:
        leaf_fn = getattr(support_inbox_paging, name)
        assert getattr(support_inbox_core, name) is leaf_fn
        assert getattr(support_inbox, name) is leaf_fn
        assert getattr(support_routes, name) is leaf_fn


def test_module_home_is_leaf():
    for name in MOVED:
        fn = getattr(support_inbox_paging, name)
        assert fn.__module__ == "support_inbox_paging"


def test_leaf_does_not_load_core():
    code = (
        "import support_inbox_paging, sys; "
        "sys.exit(1 if 'support_inbox_core' in sys.modules else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True)
    assert result.returncode == 0


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(support_inbox_paging, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        fn = getattr(support_inbox_paging, name)
        blob = b"csupport_inbox_core\n" + name.encode() + b"\n."
        assert pickle.loads(blob) is fn


def test_cursor_round_trip(app_ctx):
    for cursor in ((0, 0, 1), (1, 1700000000000, 42)):
        arg = support_inbox_paging._cursor_arg(cursor)
        assert support_inbox_paging._parse_cursor(arg) == cursor
        assert support_inbox_core._parse_cursor(arg) == cursor


def test_cursor_rejects_bogus_and_tampered(app_ctx):
    assert support_inbox_paging._parse_cursor("") is None
    assert support_inbox_paging._parse_cursor("bogus") is None
    arg = support_inbox_paging._cursor_arg((1, 5, 9))
    tampered = arg[:-1] + ("0" if arg[-1] != "0" else "1")
    assert support_inbox_paging._parse_cursor(tampered) is None
    assert support_inbox_paging._parse_cursor("2.5.9.deadbeef") is None


def test_snapshot_round_trip(app_ctx):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE support_messages (id INTEGER)")
    conn.execute("CREATE TABLE support_replies (id INTEGER)")
    snap = support_inbox_paging._make_snapshot(conn)
    assert snap[1:] == (0, 0)
    arg = support_inbox_paging._snapshot_arg(snap)
    assert support_inbox_paging._parse_snapshot(arg) == snap
    conn.execute("INSERT INTO support_messages (id) VALUES (7)")
    conn.execute("INSERT INTO support_replies (id) VALUES (3)")
    snap = support_inbox_paging._make_snapshot(conn)
    assert snap[1:] == (7, 3)
    arg = support_inbox_core._snapshot_arg(snap)
    assert support_inbox_core._parse_snapshot(arg) == snap


def test_snapshot_rejects_bogus_and_tampered(app_ctx):
    assert support_inbox_paging._parse_snapshot("") is None
    assert support_inbox_paging._parse_snapshot("bogus") is None
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE support_messages (id INTEGER)")
    conn.execute("CREATE TABLE support_replies (id INTEGER)")
    arg = support_inbox_paging._snapshot_arg(
        support_inbox_paging._make_snapshot(conn))
    tampered = arg[:-1] + ("0" if arg[-1] != "0" else "1")
    assert support_inbox_paging._parse_snapshot(tampered) is None


def test_leaf_is_patch_target(app_ctx, monkeypatch):
    # The leaf resolves the signing helper through its own
    # binding: patching the leaf breaks its round trip, which
    # is the documented patch seam after the move.
    arg = support_inbox_paging._cursor_arg((1, 5, 9))
    monkeypatch.setattr(
        support_inbox_paging, "_cursor_sig", lambda *a: "0" * 32)
    assert support_inbox_paging._parse_cursor(arg) is None
