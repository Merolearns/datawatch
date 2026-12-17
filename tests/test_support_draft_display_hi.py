"""Track HI: draft display helpers in support_draft_display."""

import subprocess
import sys

import pilot
import support_draft_display
import support_drafts
import support_routes

MOVED = [
    "DRAFT_LABEL_PREVIEW_CHARS", "DRAFT_MAX_AGE_DAYS",
    "DRAFT_PREVIEW_CHARS", "DRAFT_PREVIEW_LINES",
    "DRAFT_SOURCES", "DRAFT_UNDO_MINUTES",
    "_annotate_draft", "_discarded_drafts",
    "_draft_label_preview", "_draft_label_time",
    "_draft_preview", "_flash_restore_focus",
    "_form_draft_id", "_now", "_operator_drafts",
    "_pop_restore_focus",
]


def test_moved_names_identical():
    assert len(MOVED) == 16
    for name in MOVED:
        assert getattr(support_drafts, name) is getattr(
            support_draft_display, name), name
        assert getattr(support_routes, name) is getattr(
            support_draft_display, name), name
    assert pilot._draft_label_preview is \
        support_draft_display._draft_label_preview
    assert pilot.DRAFT_UNDO_MINUTES == \
        support_draft_display.DRAFT_UNDO_MINUTES


def test_leaf_imports_without_support_drafts():
    code = (
        "import sys; import support_draft_display; "
        "assert 'support_drafts' not in sys.modules; "
        "assert 'support_routes' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_preview_label_and_annotate_round_trip():
    preview, truncated = support_draft_display._draft_preview(
        "one\ntwo\nthree")
    assert preview == "one\ntwo ..."
    assert truncated is True
    assert support_draft_display._draft_label_preview(
        "  hello   world  ") == "hello world"
    assert support_draft_display._draft_label_time(
        "2026-01-02T03:04:05+00:00") == "2026-01-02 03:04:05 UTC"
    assert support_draft_display._draft_label_time(
        "garbage") == "time not recorded"
    draft = support_draft_display._annotate_draft({
        "body": "hello draft", "kind": "reply",
        "created_at": "2026-01-02T03:04:05+00:00",
        "source": "older",
    })
    assert draft["label_preview"] == "hello draft"
    assert draft["source_label"] == \
        support_draft_display.DRAFT_SOURCES["older"]
    assert draft["expires"] == "2026-01-09"


def test_listing_round_trip(tmp_path):
    db = str(tmp_path / "drafts.db")
    conn = support_routes._connect(db)
    conn.execute(
        "INSERT INTO support_messages (id, user_id, subject,"
        " body, created_at) VALUES"
        " (1, 1, 's', 'b', '2026-01-01')")
    conn.commit()
    support_routes._save_draft(conn, 1, 1, "reply", "hello draft")
    drafts = support_draft_display._operator_drafts(conn, 1)
    assert [d["body"] for d in drafts] == ["hello draft"]
    assert drafts[0]["label_preview"] == "hello draft"
    assert support_draft_display._discarded_drafts(conn, 1) == []
    conn.close()
