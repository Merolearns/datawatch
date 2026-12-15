"""Track DO: announcement after focus settles.

The live region is populated only after two animation
frames plus a short delay following the focus move, so
the announcement is not coalesced with focus. Focus and
announcement stamp performance timestamps the harness
compares to prove the order.
"""

from pathlib import Path

import pytest

from app import create_app
from test_focus_restore_dk import (
    older_draft_id, park, setup_admin)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, app.test_client(), db


def test_announce_waits_for_focus_to_settle():
    js = (ROOT / "static" / "app.js").read_text()
    block = js.split("var applyRestore")[1]
    block = block.split("if (restoreBox || restoreLive)")[0]
    # Focus happens before the announcement schedule.
    assert block.index("restoreBox.focus()") < \
        block.index("requestAnimationFrame")
    # Two frames, then the short delay, then text.
    assert block.count("requestAnimationFrame") == 3
    assert "window.requestAnimationFrame(function () {" in block
    assert "window.requestAnimationFrame(announce)" in block
    announce = block.split("var announce")[1]
    assert announce.index("setTimeout") < \
        announce.index("restoreLive.textContent = text")
    assert "}, 100);" in announce
    # Fallback when rAF is unavailable.
    assert "} else {\n            announce();" in block
    # Measured order stamps for the harness.
    assert '"data-restore-focused-at"' in block
    assert '"data-restore-announced-at"' in block
    assert "window.performance.now()" in block


def test_harness_asserts_focus_first_order():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert driver.count(
        'state.restoreOrder === "focus-first"') == 2
    assert driver.count('"focus-first"') >= 2
    assert "data-restore-focused-at" in driver
    assert "data-restore-announced-at" in driver
    assert '" restore-order " + state.restoreOrder' in driver


def test_accessibility_virtual_cursor_note(app_client):
    app, client, db = app_client
    page = client.get(
        "/accessibility").get_data(as_text=True)
    assert "virtual cursor cannot be detected" in page
    assert "after focus settles" in page
    assert "stays visible beside the box" in page
    # Still no screen-reader support claim.
    assert "not yet completed a screen-reader pass" in page


def test_no_js_and_reduced_motion_unchanged(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older reply text here.")
    park(client, mid, "Newer reply text here.")
    draft_id = older_draft_id(db, mid)
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": draft_id},
        follow_redirects=True).get_data(as_text=True)
    # No-JS: visible status server rendered, box marked.
    assert "restored into this box" in page
    assert "data-restore-focus" in page
    # Reduced motion: stylesheet gates remain, and the
    # announcement path does not depend on motion
    # settings, so it still fires for those users.
    css = "".join(
        p.read_text()
        for p in (ROOT / "static").glob("*.css"))
    assert "prefers-reduced-motion: reduce" in css
    assert "prefers-reduced-motion: no-preference" in css
    js = (ROOT / "static" / "app.js").read_text()
    block = js.split("var applyRestore")[1]
    block = block.split("if (restoreBox || restoreLive)")[0]
    assert "matchMedia" not in block
    assert "prefers-reduced-motion" not in block


def test_pending_announcement_cancellable():
    js = (ROOT / "static" / "app.js").read_text()
    block = js.split("var applyRestore")[1]
    assert "interactedBefore" in block
    assert 'document.visibilityState !== "visible"' in block
    assert "restoreLoadedAt > 120000" in block
    # Own focus move is not interaction, and no scroll
    # listener cancels on the focus scroll itself.
    assert 'event.target === restoreBox' in js
    restore = js.split("if (restoreBox || restoreLive)")[1]
    restore = restore.split("var notice")[0]
    assert '"scroll", markInteracted' not in restore
    # Live region is polite role=status, never assertive.
    template = (ROOT / "templates"
                / "admin_support.html").read_text()
    assert 'role="status"' in template
    assert 'aria-live="assertive"' not in template
