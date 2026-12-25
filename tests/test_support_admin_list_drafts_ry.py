"""Track RY pins: admin list draft grouping leaf.

The grouping assembly of the admin support thread list
page (current and older parked drafts, discarded draft
groups, the restore focus pop, and orphan drafts) lives
in support_admin_list_drafts; support_admin_list
re-exports it identically and the view keeps its module
home on support_admin_list.
"""

import pickle
import subprocess
import sys

from flask import Flask

import support_admin_list
import support_admin_list_drafts
import support_draft_focus
import support_routes

LEAF = support_admin_list_drafts._organize_drafts

_APP = Flask(__name__)
_APP.secret_key = "ry-pin"


def _organize(*args):
    # The grouping pops the restore flash from the Flask
    # session, so direct calls run in a request context
    # like the view does.
    with _APP.test_request_context():
        return LEAF(*args)


def _draft(mid, kind, did, subject=None):
    d = {"message_id": mid, "kind": kind, "id": did}
    if subject is not None:
        d["subject"] = subject
    return d


def test_reexport_identity():
    assert support_admin_list._organize_drafts is LEAF


def test_module_home():
    assert LEAF.__module__ == "support_admin_list_drafts"


def test_pop_collaborator_identity():
    assert support_admin_list_drafts._pop_restore_focus is \
        support_draft_focus._pop_restore_focus
    assert support_admin_list_drafts._pop_restore_focus is \
        support_routes._pop_restore_focus


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import support_admin_list_drafts; "
        "bad = [m for m in ('support_admin_list', "
        "'support_routes', 'support_admin_thread') "
        "if m in sys.modules]; "
        "sys.exit(1 if bad else 0)")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    fn = pickle.loads(pickle.dumps(LEAF, protocol=2))
    assert fn is LEAF


def test_pickle_old_path_resolves_through_reexport():
    module = LEAF.__module__
    try:
        LEAF.__module__ = "support_admin_list"
        data = pickle.dumps(LEAF, protocol=2)
    finally:
        LEAF.__module__ = module
    assert pickle.loads(data) is LEAF


def test_grouping_current_and_older_round_trip():
    drafts = [_draft(1, "reply", 10), _draft(1, "reply", 9),
              _draft(1, "note", 8), _draft(2, "reply", 7)]
    by_msg, older, groups, focus, orphans = _organize(
        drafts, [], "", {1, 2})
    assert by_msg[1]["reply"]["id"] == 10
    assert by_msg[1]["note"]["id"] == 8
    assert by_msg[2]["reply"]["id"] == 7
    assert [d["id"] for d in older[1]["reply"]] == [9]
    assert groups == []
    assert focus is None
    assert orphans == []


def test_discarded_grouping_round_trip():
    discarded = [_draft(1, "reply", 20, "Hi"),
                 _draft(1, "reply", 19),
                 _draft(2, "note", 18, ""),
                 _draft(1, "note", 17, "Yo")]
    _, _, groups, _, _ = _organize([], discarded, "", set())
    assert [(g["message_id"], g["kind"]) for g in groups] == [
        (1, "reply"), (2, "note"), (1, "note")]
    assert groups[0]["subject"] == "Hi"
    assert [d["id"] for d in groups[0]["drafts"]] == [20, 19]
    assert groups[1]["subject"] == ""


def test_orphan_round_trip_and_no_mutation():
    drafts = [_draft(1, "reply", 10), _draft(3, "note", 6),
              _draft(3, "note", 5)]
    by_msg, _, _, _, orphans = _organize(drafts, [], "", {1})
    assert len(orphans) == 1
    assert orphans[0]["id"] == 6
    assert [d["id"] for d in orphans[0]["older"]] == [5]
    assert "older" not in by_msg[3]["note"]


def test_restore_focus_round_trip():
    drafts = [_draft(7, "reply", 42)]
    with _APP.test_request_context():
        nonce = support_draft_focus._flash_restore_focus(
            7, "reply", 42, "draft body text")
        _, _, _, focus, _ = LEAF(drafts, [], nonce, {7})
        assert focus is not None
        assert focus["message_id"] == 7
        assert focus["draft_id"] == 42
        _, _, _, focus2, _ = LEAF(drafts, [], nonce, {7})
        assert focus2 is None


def test_patch_leaf_does_not_reach_resident(monkeypatch):
    monkeypatch.setattr(
        support_admin_list_drafts, "_organize_drafts",
        lambda *a: None)
    assert support_admin_list._organize_drafts is LEAF


def test_patch_resident_facade_binding(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        support_admin_list, "_organize_drafts", sentinel)
    assert support_admin_list._organize_drafts is sentinel


def test_empty_inputs():
    assert _organize([], [], "", set()) == ({}, {}, [], None, [])
