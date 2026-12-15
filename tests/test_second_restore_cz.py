"""Track CZ: second conversation restore proof.

The two-sections stale-salt step proved a Restore
button exists in the second real conversation, not
that restoring there lands in its own reply box. The
driver now restores the older parked version in the
second thread (after the tab-stop bound, since the
restore parks more versions and reloads the page),
asserts the exact older text in the second box, the
newest text still present as a parked version, and
the main reply box unchanged.

Driver steps find conversations by exact subject
heading, so the seed now fails loudly if seeded
support subjects are not unique, instead of a step
silently acting on the first matching section.

The stale-paste step also asserts its status line is
visible (rendered box, not display:none or
visibility:hidden), not only present in the DOM.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_second_restore_step_required_and_scoped():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-second-restore"' in proof
    assert 'step("admin-second-restore"' in driver
    start = driver.index("Second conversation restore")
    end = driver.index("The restore reload closed")
    block = driver[start:end]
    # Restore search scoped to the second section.
    assert "inSecondSection" in block
    assert '"Second proof support thread"' in block
    # Exact before and after text, main unchanged.
    assert "Newest second parked reply version." in block
    assert "Older second parked reply version." in block
    assert "mainReplyBefore" in block
    assert "mainRestoreCountBefore" in block
    # Wait proves the value survived the reload.
    assert "__proofPreRestore" in block
    # Runs after the tab-stop bound it would disturb.
    assert driver.index('step("admin-tab-stops"') < start


def test_seed_subjects_unique():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    assert "seeded support subjects must be unique" in proof
    assert "GROUP BY subject HAVING n > 1" in proof
    assert '"Second proof support thread")' in proof


def test_stale_paste_status_visible():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    start = driver.index("Stale paste (track BW)")
    end = driver.index('step("admin-stale-paste-cleared"')
    block = driver[start:end]
    assert "statusVisible" in block
    assert "getBoundingClientRect" in block
    assert 'style.display !== "none"' in block
    assert 'style.visibility !== "hidden"' in block
    assert "Number(style.opacity) > 0" in block
    step_block = driver[end:end + 600]
    assert "state.statusVisible" in step_block
