"""Track DM: restore announcement live region.

The visible restore status is server rendered, but
role=status present at first render may not announce
in every screen reader. An empty live region beside
it is populated by app.js after load, which is the
change screen readers announce. A background tab
defers focus and announcement until it is seen.
"""

import re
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


def test_live_region_empty_at_render(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older reply text here.")
    park(client, mid, "Newer reply text here.")
    draft_id = older_draft_id(db, mid)
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": draft_id},
        follow_redirects=True).get_data(as_text=True)
    # Visible status text stays for no-JS readers and
    # aria-describedby, without role=status.
    assert re.search(
        r'<p class="note" id="restore-focus-status-%d'
        r'-reply">Reply version #%d restored into '
        r'this box: Older reply text here\.</p>'
        % (mid, draft_id), page)
    # Live region renders empty; app.js fills it.
    assert (
        '<span class="sr-only" role="status" '
        'data-restore-live id="restore-live-%d-reply">'
        '</span>' % mid) in page
    assert page.count("data-restore-live") == 1
    assert 'aria-describedby="restore-focus' \
        not in page
    # Refresh: flash popped, no live region.
    again = client.get(
        "/admin/support").get_data(as_text=True)
    assert "data-restore-live" not in again


def test_ordinary_load_no_live_region(app_client):
    app, client, db, mid = setup_admin(app_client)
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "data-restore-live" not in page


def test_live_region_js_pins():
    js = (ROOT / "static" / "app.js").read_text()
    assert "[data-restore-live]" in js
    assert "restoreLive.textContent = text" in js
    assert "visibilitychange" in js
    assert "restoreInteracted" in js
    assert "120000" in js
    assert "wheel" in js
    assert "applyRestore(true)" in js
    # Announcement waits for the tab to be seen.
    assert 'document.visibilityState === "visible"' in js


def test_harness_waits_for_live_text():
    driver = (
        ROOT / "scripts"
        / "rendered_proof_driver.js").read_text()
    assert driver.count("[data-restore-live]") >= 4
    assert driver.count(
        "live.textContent.includes("
        "'restored into this box')") == 2
