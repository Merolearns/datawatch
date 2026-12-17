"""Track FW: inbox helpers split from support_inbox."""

import subprocess
import sys

import support_inbox
import support_inbox_core
import support_routes

MOVED = [
    "_cursor_arg", "_parse_cursor", "_parse_snapshot",
    "_make_snapshot", "_snapshot_arg", "_insert_final_reply",
    "_record_event", "_thread_version", "_stale_warning",
    "_carry_clear_salt",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(support_inbox, name) is getattr(
            support_inbox_core, name)
        assert getattr(support_routes, name) is getattr(
            support_inbox_core, name)


def test_leaf_imports_without_inbox():
    code = (
        "import sys; import support_inbox_core; "
        "assert 'support_inbox' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_cursor_snapshot_round_trip(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "fw.db"))
    with app.app_context():
        cursor = (0, 1700000000, 7)
        arg = support_inbox_core._cursor_arg(cursor)
        assert support_inbox_core._parse_cursor(arg) == cursor
        assert support_inbox_core._parse_cursor("bogus") is None
        assert support_inbox_core._parse_snapshot("bogus") is None
        snap = (1700000000000, 3, 5)
        arg = support_inbox_core._snapshot_arg(snap)
        assert support_inbox_core._parse_snapshot(arg) == snap


def test_admin_route_still_registered(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "fw.db"))
    rules = {
        (rule.rule, rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/admin/support", "pilot.admin_support") in rules
    assert len(list(app.url_map.iter_rules())) == 110
