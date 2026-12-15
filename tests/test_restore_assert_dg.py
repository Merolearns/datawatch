"""Track DG: restore assertion fix.

CI rendered proof failed admin-second-restore though
the restore itself worked: correct label, correct
second box after, main box unchanged. The step read
the focused label and its section in two separate
evaluates, so a focus shift between reads could
report a correct restore as out of section, and the
failure detail named none of the other clauses. Both
restore steps now read label and section atomically
and report every clause; the parked timestamp regex
accepts minute or second precision.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_atomic_focus_read_and_diagnostics():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert "secondRestoreFocus" in driver
    assert "secondNoteRestoreFocus" in driver
    assert "in-section " in driver
    assert "label-ok " in driver
    assert "labels-after " in driver
    assert "main-restore-count " in driver
    # Parked regex accepts both precisions, both steps.
    assert driver.count(
        r"(?::\\d{2})?)\\s+UTC") == 2
    # Distinct-label proof unchanged.
    assert "secondReplyLabelOk" in driver
    assert "secondNoteLabelOk" in driver
    assert ":05 UTC" in driver
    assert ":25 UTC" in driver
