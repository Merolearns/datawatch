"""Track CW: stale paste status read from its own form.

The main section holds one restore form per kind, and
the note form can precede the reply form, so reading
the first carry status in the section read the note
form's empty status while the paste-cleared line sat
in the reply form. The driver now reads the status
from the carry field's own form, and the remaining
admin steps derive the main conversation from its
heading instead of the first data-conversation
element on the page (the discarded group).
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_stale_paste_status_from_carry_form():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    start = driver.index("Stale paste (track BW)")
    end = driver.index("admin-stale-paste-cleared")
    block = driver[start:end]
    assert "carryForm" in block
    assert 'main.querySelector(\n        "[data-carry-status]")' \
        not in block
    # No admin step may take the main conversation id
    # from the first data-conversation element: the
    # discarded group renders before the conversations.
    admin = driver[driver.index("Admin displacement"):]
    assert "querySelector('[data-conversation]')" \
        not in admin
    assert 'querySelector(\n        "[data-conversation]")' \
        not in admin
