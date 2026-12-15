"""Track CX: stale paste opens the reply preserve field.

Drafts render ordered by kind, so the note draft block
precedes the reply block in the main conversation
section. The stale-paste harness step tabbed to the
first preserve summary in the section, which belongs
to the note restore form; opening it left the reply
carry field inside a closed disclosure, never
tabbable, so the paste was typed nowhere and the step
read an empty carry and an empty status. Before the
main-section scoping, the step accidentally used the
discarded group's carry field, which is why it passed.

The app side was audited and needs no change: carry
sync, clear propagation, stale paste, and cross-form
sync all match within the same conversation and kind
(conversationSections / conversationCarries in
static/app.js). The driver now picks the summary
whose own form holds the reply carry field and
asserts both tab searches found their target.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_stale_paste_opens_reply_preserve_form():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    start = driver.index("Stale paste (track BW)")
    end = driver.index("admin-stale-paste-cleared")
    block = driver[start:end]
    # Summary predicate requires the reply carry field
    # in the summary's own form.
    assert 'querySelector("[data-current-body=' in block
    assert "summaryHit" in block
    assert "carryHit" in block


def test_carry_sync_scoped_by_conversation_and_kind():
    app = (ROOT / "static" / "app.js").read_text()
    # Carry matching walks only sections carrying the
    # same data-conversation id, for the same kind.
    assert "function conversationSections(el)" in app
    assert "function conversationCarries(el, kind)" in app
    assert "'[data-conversation=\"' + id + '\"]'" in app
    # Clear propagation and the stale-paste sibling
    # check both go through the scoped lookup.
    assert app.count("conversationCarries(carry, kind)") >= 2
