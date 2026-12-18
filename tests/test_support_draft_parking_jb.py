"""Track JB: support draft parking storage split pins.

The parking slice moved verbatim from support_drafts.py into
support_draft_parking.py; support_drafts and support_routes
re-export every moved name identically.
"""

import subprocess
import sys

import support_draft_parking
import support_drafts
import support_routes

MOVED = [
    "MAX_BODY", "_SECRET_PATTERNS", "redact_secrets",
    "DRAFT_VERSION_CAP", "DRAFT_DISCARDED_CAP",
    "_next_draft_stamp", "_cap_discarded", "_save_draft",
    "_discard_draft", "_undiscard_draft", "_clear_draft",
    "_draft_versions_left",
]


def test_moved_names_identical():
    assert len(MOVED) == 12
    for name in MOVED:
        assert getattr(support_drafts, name) is \
            getattr(support_draft_parking, name), name
        assert getattr(support_routes, name) is \
            getattr(support_draft_parking, name), name
    assert support_draft_parking.MAX_BODY == 4000
    assert support_draft_parking.DRAFT_VERSION_CAP == 5
    assert support_draft_parking.DRAFT_DISCARDED_CAP == 5


def test_leaf_imports_without_resident():
    code = (
        "import sys; import support_draft_parking; "
        "assert 'support_drafts' not in sys.modules; "
        "assert 'support_routes' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_redaction_round_trip():
    text = support_draft_parking.redact_secrets(
        "see /share/abcdefghijklmnop1234 and "
        "sk-abcdefghijklmnop now")
    assert "abcdefghijklmnop" not in text
    assert text.count("[redacted]") == 2


def test_park_discard_undo_clear_round_trip(tmp_path):
    db = str(tmp_path / "parking.db")
    conn = support_routes._connect(db)
    conn.execute(
        "INSERT INTO support_messages (id, user_id, subject,"
        " body, created_at) VALUES"
        " (1, 1, 's', 'b', '2026-01-01')")
    conn.commit()
    park = support_draft_parking
    assert park._save_draft(conn, 1, 1, "reply", "v1") == 0
    assert park._save_draft(conn, 1, 1, "reply", "v1") == 0
    assert park._draft_versions_left(conn, 1, 1, "reply") == 1
    assert park._discard_draft(conn, 1, 1, "reply") is True
    assert park._draft_versions_left(conn, 1, 1, "reply") == 0
    draft_id = conn.execute(
        "SELECT id FROM support_drafts").fetchone()[0]
    restored, evicted, expired = park._undiscard_draft(
        conn, 1, 1, "reply", draft_id)
    assert (restored, evicted, expired) == (True, 0, False)
    assert park._draft_versions_left(conn, 1, 1, "reply") == 1
    park._clear_draft(conn, 1, 1, "reply", draft_id=draft_id)
    assert park._draft_versions_left(conn, 1, 1, "reply") == 0
    conn.close()
