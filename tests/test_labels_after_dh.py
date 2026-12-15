"""Track DH: labels-after assertion.

CI diagnostics named the failing clause: after the
second-conversation reply restore, labels-after held
three labels, because earlier steps park the held
reply text as its own version beside Middle and
Newest. The assertion expected exactly two. Both
restore steps now assert Older is gone, Middle and
Newest remain, and every extra label is the named
held text, so no proof is weakened.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_labels_after_allows_named_held_text():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    # Reply step: Older absent, held text named.
    assert "secondReplyLabelsAfter" in driver
    assert "!state.secondReplyLabelsAfter.some" in driver
    assert 'label.includes("Second held reply text.")' \
        in driver
    assert "state.secondReplyLabelsAfter.length === 2" \
        not in driver
    # Note step: same audit, labels-after collected
    # and reported in the failure detail.
    assert "secondNoteLabelsAfter" in driver
    assert "!state.secondNoteLabelsAfter.some" in driver
    assert driver.count("labels-after ") >= 2
