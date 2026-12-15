"""Track DB: second conversation note restore proof.

Track CZ proved reply restore in the second real
conversation. Note kind was unproven, the expanded
post-restore DOM had no tab-stop bound, and the
stale-paste step did not prove the sibling note
status stayed unchanged.

The seed now parks note versions in the second
conversation; the driver restores the older one,
asserts exact text in the second note box, the
newest text still present as a parked version, and
the main note box and restore buttons unchanged.
After both restores it reopens disclosures and
bounds tab stops on the expanded DOM. The
stale-paste step captures the sibling note status
before the reply clear and asserts it is unchanged
after.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_second_note_seeded_and_step_required():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert "Older second parked note version." in proof
    assert "Newest second parked note version." in proof
    assert '"admin-second-note-restore"' in proof
    assert 'step("admin-second-note-restore"' in driver
    start = driver.index(
        "Second conversation note restore")
    end = driver.index(
        'step("admin-post-restore-tab-stops"')
    block = driver[start:end]
    assert "inSecondSection" in block
    assert '"Restore note version"' in block
    assert "Newest second parked note version." in block
    assert "Older second parked note version." in block
    assert "mainNoteBefore" in block
    assert "mainNoteRestoreCountBefore" in block
    assert "__proofPreNoteRestore" in block
    # Note restore runs after reply restore.
    assert driver.index(
        'step("admin-second-restore"') < start


def test_post_restore_tab_bound_required():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-post-restore-tab-stops"' in proof
    start = driver.index(
        'step("admin-post-restore-tab-stops"')
    block = driver[start:start + 400]
    assert "postTabs.length >= 15" in block
    assert "postTabs.length <= 110" in block


def test_stale_paste_sibling_status_unchanged():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    start = driver.index("Stale paste (track BW)")
    end = driver.index('step("admin-stale-paste-cleared"')
    block = driver[start:end]
    assert "siblingStatusBefore" in block
    assert '[data-current-body="note"]' in block
    step_block = driver[end:end + 900]
    assert ("state.siblingStatus === "
            "siblingStatusBefore") in step_block
