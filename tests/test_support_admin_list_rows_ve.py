"""Track VE pins: the admin support list per-row assembly
lives in support_admin_list_rows.

The assembly (note annotation, draft grouping, attaching
replies, notes, events, versions, and drafts to each page
row, and the next-page cursor) moved out of
support_admin_list.admin_support verbatim. The view, the
snapshot-pinned page query, and the template render stay
in support_admin_list; the view's module home and the
route map are unchanged. The leaf resolves every
collaborator through the support_admin_list module object
at call time, so patching a collaborator name on
support_admin_list governs the assembly exactly as it
governed the inline original.
"""

import dis
import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import pytest  # noqa: E402

import support_admin_list  # noqa: E402
import support_admin_list_rows  # noqa: E402
from support_admin_list_rows import _assemble_rows  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def app_ctx(tmp_path):
    # The draft grouping pops a restore-focus flash from
    # the session and the cursor argument is signed with
    # the app secret, so direct assembly calls run inside
    # a request context, as the view itself does.
    from app import create_app
    app = create_app(str(tmp_path / "probe.db"))
    with app.test_request_context():
        yield app


def _note(nid, corrects=None, author="op"):
    return {"id": nid, "corrects_note_id": corrects,
            "author": author,
            "created_at": "2026-12-03T10:00:00+00:00",
            "body": "note %d" % nid}


def _inputs():
    rows = [
        {"id": 5, "handled_flag": 0, "activity": 42},
        {"id": 7, "handled_flag": 1, "activity": 3},
    ]
    replies = {5: [{"id": 1, "body": "r1"}], 7: []}
    notes = {5: [_note(1), _note(2, corrects=1),
                 _note(3, corrects=2)],
             7: [_note(4)]}
    events = {5: [{"id": 1, "event": "handled"}], 7: []}
    versions = {5: 9, 7: 2}
    drafts = [
        {"message_id": 5, "kind": "reply", "body": "current"},
        {"message_id": 5, "kind": "reply", "body": "older"},
        {"message_id": 99, "kind": "note", "body": "orphan"},
    ]
    discarded = [
        {"message_id": 7, "kind": "reply", "body": "gone",
         "subject": "Subj"},
    ]
    return rows, replies, notes, events, versions, drafts, discarded


def test_identity_and_module_home():
    assert support_admin_list._assemble_rows is _assemble_rows
    assert _assemble_rows.__module__ == "support_admin_list_rows"
    # The view itself stayed resident.
    assert support_admin_list.admin_support.__module__ == (
        "support_admin_list")


def test_leaf_globals_are_only_the_resident_module():
    globals_loaded = {
        i.argval for i in dis.get_instructions(_assemble_rows)
        if i.opname == "LOAD_GLOBAL"}
    assert globals_loaded == {"_support_admin_list_module", "len"}


def test_import_orders_in_subprocesses():
    code = (
        "import {first}, {second}\n"
        "assert {second}._assemble_rows is "
        "support_admin_list_rows._assemble_rows\n"
        "print('ok')\n")
    for first, second in (
            ("support_admin_list_rows", "support_admin_list"),
            ("support_admin_list", "support_admin_list_rows")):
        out = subprocess.run(
            [sys.executable, "-c",
             code.format(first=first, second=second)],
            cwd=ROOT, capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == "ok"


def test_leaf_import_loads_no_app_or_pilot():
    code = (
        "import sys\n"
        "import support_admin_list_rows\n"
        "assert 'support_admin_list' in sys.modules\n"
        "assert 'app' not in sys.modules\n"
        "assert 'pilot' not in sys.modules\n"
        "print('ok')\n")
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path_protocol2():
    fn = pickle.loads(pickle.dumps(_assemble_rows, protocol=2))
    assert fn is _assemble_rows


def test_round_trip_assembly(app_ctx):
    (rows, replies, notes, events, versions, drafts,
     discarded) = _inputs()
    (next_cursor, discarded_groups, restore_focus,
     orphans) = _assemble_rows(
        rows, replies, notes, events, versions, drafts,
        discarded, "", False)
    assert next_cursor is None
    assert restore_focus is None
    first, second = rows
    assert first["replies"] == replies[5]
    assert first["notes"] == notes[5]
    assert first["events"] == events[5]
    assert first["thread_version"] == 9
    assert first["thread_full"] is False
    # The three-note chain: notes 1 and 2 are superseded,
    # note 3 is current, and the root note carries the
    # chain summary entry.
    assert [n["id"] for n in first["visible_notes"]] == [3]
    assert [n["id"] for n in first["superseded_notes"]] == [1, 2]
    assert [n["id"] for n in first["chains"]] == [1]
    assert [n["id"] for n in second["visible_notes"]] == [4]
    assert second["chains"] == []
    # Draft grouping: current draft on the shown message,
    # the older version behind it, and the unshown draft
    # reported as an orphan copy.
    assert first["drafts"]["reply"]["body"] == "current"
    assert [d["body"] for d in first["draft_older"]["reply"]] == [
        "older"]
    assert second["drafts"] == {}
    assert [d["body"] for d in orphans] == ["orphan"]
    assert orphans[0]["older"] == []
    assert len(discarded_groups) == 1
    assert discarded_groups[0]["message_id"] == 7
    assert discarded_groups[0]["kind"] == "reply"
    assert [d["body"] for d in discarded_groups[0]["drafts"]] == [
        "gone"]


def test_round_trip_empty_page(app_ctx):
    result = _assemble_rows([], {}, {}, {}, {}, [], [], "", True)
    assert result == (None, [], None, [])


def test_thread_full_at_cap(app_ctx):
    cap = support_admin_list.MAX_THREAD_REPLIES
    row = {"id": 5, "handled_flag": 0, "activity": 0}
    replies = {5: [{"id": i} for i in range(cap)]}
    _assemble_rows([row], replies, {5: []}, {5: []}, {5: 1},
                   [], [], "", False)
    assert row["thread_full"] is True
    row2 = {"id": 5, "handled_flag": 0, "activity": 0}
    replies2 = {5: [{"id": i} for i in range(cap - 1)]}
    _assemble_rows([row2], replies2, {5: []}, {5: []}, {5: 1},
                   [], [], "", False)
    assert row2["thread_full"] is False


def test_patch_resident_collaborators_govern(app_ctx, monkeypatch):
    seen = {}

    def fake_annotate(note_list):
        seen["annotated"] = [n["id"] for n in note_list]
        for n in note_list:
            n["is_superseded"] = False
            n["chain_root"] = n["id"]
            n["chain_ids"] = [n["id"]]

    def fake_cursor(cursor):
        seen["cursor"] = cursor
        return "CURSOR"

    monkeypatch.setattr(
        support_admin_list, "_annotate_notes", fake_annotate)
    monkeypatch.setattr(
        support_admin_list, "_cursor_arg", fake_cursor)
    monkeypatch.setattr(
        support_admin_list, "MAX_THREAD_REPLIES", 1)
    row = {"id": 5, "handled_flag": 1, "activity": 7}
    (next_cursor, _, _, _) = _assemble_rows(
        [row], {5: [{"id": 1}]}, {5: [_note(8)]}, {5: []},
        {5: 3}, [], [], "", True)
    assert seen["annotated"] == [8]
    assert seen["cursor"] == (1, 7, 5)
    assert next_cursor == "CURSOR"
    assert row["thread_full"] is True
    assert row["thread_version"] == 3


def test_patch_resident_organize_governs(app_ctx, monkeypatch):
    sentinel_groups = [object()]
    sentinel_orphans = [object()]
    monkeypatch.setattr(
        support_admin_list, "_organize_drafts",
        lambda d, dd, nonce, shown: (
            {}, {}, sentinel_groups, "FOCUS", sentinel_orphans))
    row = {"id": 5, "handled_flag": 0, "activity": 0}
    (_, groups, focus, orphans) = _assemble_rows(
        [row], {5: []}, {5: []}, {5: []}, {5: 1}, [], [], "",
        False)
    assert groups is sentinel_groups
    assert focus == "FOCUS"
    assert orphans is sentinel_orphans
    assert row["drafts"] == {}
    assert row["draft_older"] == {}


def test_patch_leaf_name_does_not_rebind_resident(monkeypatch):
    monkeypatch.setattr(
        support_admin_list_rows, "_assemble_rows",
        lambda *a: None)
    assert support_admin_list._assemble_rows is not None
    assert support_admin_list._assemble_rows.__module__ == (
        "support_admin_list_rows")
    assert support_admin_list._assemble_rows.__name__ == (
        "_assemble_rows")


def test_cursor_value_with_app_context(app_ctx):
    (rows, replies, notes, events, versions, drafts,
     discarded) = _inputs()
    (next_cursor, _, _, _) = _assemble_rows(
        rows, replies, notes, events, versions, drafts,
        discarded, "", True)
    expected = support_admin_list._cursor_arg((1, 3, 7))
    assert next_cursor == expected


def test_route_map_unchanged(tmp_path):
    from app import create_app
    app = create_app(str(tmp_path / "probe.db"))
    rules = {
        (r.rule, tuple(sorted(
            m for m in r.methods if m in ("GET", "POST"))),
         r.endpoint)
        for r in app.url_map.iter_rules()}
    assert len(app.url_map._rules) == 110
    assert ("/admin/support", ("GET",), "pilot.admin_support") in rules
