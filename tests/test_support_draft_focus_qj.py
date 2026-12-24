"""Track QJ: restore-focus flash in support_draft_focus.

The flash pair moved out of support_draft_display.py into
its own leaf. These pins hold the re-export identity, the
leaf isolation, the pickle paths, and the flash/pop round
trip (set once, consumed once, only by its own nonce and
only while the draft is still current).
"""

import datetime
import pickle
import subprocess
import sys

import pytest
from flask import Flask, session

import support_draft_display
import support_draft_focus
import support_drafts
import support_routes
import timeutil

NAMES = ("_flash_restore_focus", "_pop_restore_focus")


def test_reexport_identity():
    for name in NAMES:
        leaf = getattr(support_draft_focus, name)
        assert getattr(support_draft_display, name) is leaf
        assert getattr(support_drafts, name) is leaf
        assert getattr(support_routes, name) is leaf


def test_leaf_clock_matches_display_clock():
    assert support_draft_focus._now is not \
        support_draft_display._now
    before = timeutil.utc_now()
    value = support_draft_focus._now()
    after = timeutil.utc_now()
    assert before <= value <= after


def test_leaf_isolation():
    code = (
        "import sys; import support_draft_focus; "
        "bad = [m for m in ('support_draft_display', "
        "'support_drafts', 'support_routes') "
        "if m in sys.modules]; "
        "sys.exit(1 if bad else 0)")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in NAMES:
        fn = getattr(support_draft_focus, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in NAMES:
        payload = (
            "csupport_draft_display\n" + name + "\n.").encode()
        assert pickle.loads(payload) is \
            getattr(support_draft_focus, name)


@pytest.fixture()
def app_ctx():
    app = Flask(__name__)
    app.secret_key = "qj-test"
    with app.test_request_context():
        yield app


def _drafts(message_id=5, kind="reply", draft_id=9):
    return {message_id: {kind: {"id": draft_id}}}


def test_flash_pop_round_trip(app_ctx):
    nonce = support_draft_focus._flash_restore_focus(
        5, "reply", 9, "the restored words here")
    assert isinstance(nonce, str) and nonce
    flash = session.get("support_restore_focus")
    assert flash["message_id"] == 5
    assert flash["kind"] == "reply"
    assert flash["draft_id"] == 9
    popped = support_draft_focus._pop_restore_focus(
        nonce, _drafts())
    assert popped is flash
    assert "support_restore_focus" not in session
    # Consumed: a second pop with the same nonce is None.
    assert support_draft_focus._pop_restore_focus(
        nonce, _drafts()) is None


def test_pop_wrong_nonce_keeps_flash(app_ctx):
    nonce = support_draft_focus._flash_restore_focus(
        5, "reply", 9, "body text")
    assert support_draft_focus._pop_restore_focus(
        "not-the-nonce", _drafts()) is None
    assert "support_restore_focus" in session
    assert support_draft_focus._pop_restore_focus(
        nonce, _drafts()) is not None


def test_pop_stale_draft_returns_none(app_ctx):
    nonce = support_draft_focus._flash_restore_focus(
        5, "reply", 9, "body text")
    assert support_draft_focus._pop_restore_focus(
        nonce, _drafts(draft_id=10)) is None


def test_pop_expired_flash_returns_none_and_clears(app_ctx):
    nonce = support_draft_focus._flash_restore_focus(
        5, "note", 9, "body text")
    old = (timeutil.utc_now() - datetime.timedelta(
        seconds=200)).isoformat()
    session["support_restore_focus"] = dict(
        session["support_restore_focus"], at=old)
    assert support_draft_focus._pop_restore_focus(
        nonce, _drafts(kind="note")) is None
    assert "support_restore_focus" not in session


def test_pop_without_flash_returns_none(app_ctx):
    assert support_draft_focus._pop_restore_focus(
        "anything", _drafts()) is None
