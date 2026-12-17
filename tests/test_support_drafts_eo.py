"""Track EO: support draft parking/restore split pins.

The draft slice moved verbatim from support_routes.py into
support_drafts.py; support_routes re-exports every moved
name identically and routes are unchanged.
"""

import pilot
import support_drafts
import support_routes

MOVED = [
    "MAX_BODY", "_SECRET_PATTERNS", "redact_secrets", "_now",
    "DRAFT_MAX_AGE_DAYS", "DRAFT_VERSION_CAP",
    "DRAFT_UNDO_MINUTES", "DRAFT_DISCARDED_CAP",
    "DRAFT_PREVIEW_CHARS", "DRAFT_PREVIEW_LINES",
    "DRAFT_LABEL_PREVIEW_CHARS", "_next_draft_stamp",
    "_cap_discarded", "_save_draft", "_discard_draft",
    "_undiscard_draft", "_clear_draft",
    "_draft_versions_left", "_park_displaced",
    "MAX_EXTRA_CARRY", "DRAFT_SOURCES", "DRAFT_SOURCE_CODES",
    "_count_source_fallback", "_park_both_kinds",
    "_form_draft_id", "_draft_preview",
    "_draft_label_preview", "_draft_label_time",
    "_flash_restore_focus", "_pop_restore_focus",
    "_annotate_draft", "_operator_drafts",
    "_discarded_drafts",
]


def test_moved_names_identical():
    assert len(MOVED) == 33
    for name in MOVED:
        assert getattr(support_routes, name) is \
            getattr(support_drafts, name), name
    assert pilot._save_draft is support_drafts._save_draft
    assert pilot.redact_secrets is \
        support_drafts.redact_secrets
    assert pilot.MAX_BODY == support_drafts.MAX_BODY


def test_draft_round_trip_through_routes(tmp_path):
    db = str(tmp_path / "drafts.db")
    conn = support_routes._connect(db)
    conn.execute(
        "INSERT INTO support_messages (id, user_id, subject,"
        " body, created_at) VALUES"
        " (1, 1, 's', 'b', '2026-01-01')")
    conn.commit()
    evicted = support_routes._save_draft(
        conn, 1, 1, "reply", "hello draft")
    assert evicted == 0
    drafts = support_routes._operator_drafts(conn, 1)
    assert "hello draft" in [d["body"] for d in drafts]
    conn.close()


def test_redaction_still_applies():
    assert "[redacted]" in support_routes.redact_secrets(
        "see /share/abcdefghijklmnop1234 now")


def test_purge_sees_parked_drafts(tmp_path):
    # purge_expired_drafts stayed in support_routes; it must
    # act on the same table the drafts module parks into.
    import datetime

    db = str(tmp_path / "purge.db")
    conn = support_routes._connect(db)
    conn.execute(
        "INSERT INTO support_messages (id, user_id, subject,"
        " body, created_at) VALUES"
        " (1, 1, 's', 'b', '2026-01-01')")
    conn.commit()
    support_routes._save_draft(conn, 1, 1, "reply", "old")
    conn.commit()
    conn.close()
    later = support_routes._now() + datetime.timedelta(
        days=support_routes.DRAFT_MAX_AGE_DAYS + 1)
    assert support_routes.purge_expired_drafts(
        db, now=later) == 1
