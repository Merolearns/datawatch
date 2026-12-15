"""Track DD: tight tab bounds, exact restore labels.

The post-restore tab bound was 15-110 with the actual
count unknown. Measured locally with the task-only
rendered proof: 69 stops pre-restore, 71 after both
restores. Bounds are now actual plus/minus six, and
step details report the count beside its bound.

Restore buttons carry minute-precision labels. The
seed now parks the second conversation's older and
newest versions a minute apart, so the driver can
assert the exact label of the button it presses and
that its minute precedes the newest parked time.
Versions parked within one minute in production
share a label; there the preview text beside each
button tells them apart.

The stale-paste status must intersect the viewport,
not only have a rendered box.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _driver():
    return (ROOT / "scripts"
            / "rendered_proof_driver.js").read_text()


def test_tab_bounds_tightened_to_measured_counts():
    driver = _driver()
    start = driver.index('step("admin-tab-stops"')
    block = driver[start:start + 400]
    assert "adminTabs.length >= 63" in block
    assert "adminTabs.length <= 75" in block
    assert "(bound 63-75)" in block
    start = driver.index(
        'step("admin-post-restore-tab-stops"')
    block = driver[start:start + 400]
    assert "postTabs.length >= 65" in block
    assert "postTabs.length <= 77" in block
    assert "(bound 65-77, post = pre + 2 x held)" in block
    # Track DE seeds three versions per kind, so a
    # restore swaps the current version without
    # changing the older count or the stop count.
    assert "adminTabs.length + " \
        "2 * heldParkedVersions" in driver


def test_exact_restore_labels_asserted():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = _driver()
    # Track DE seed parks older, middle, and newest
    # inside one minute; labels must still differ.
    assert "minutes=3" in proof
    assert "Middle second parked reply version." in proof
    assert "share a minute" in proof
    for kind in ("reply", "note"):
        assert (f"Restore {kind} version #"
                in driver)
        assert f"second{kind.capitalize()}LabelOk" \
            in driver or kind == "note"
    assert "secondReplyLabelOk" in driver
    assert "secondNoteLabelOk" in driver
    assert "secondReplyLabels.includes(" in driver
    assert "secondNoteLabels.includes(" in driver
    assert "secondRestoreInSection" in driver
    assert "secondNoteRestoreInSection" in driver


def test_stale_paste_status_in_viewport():
    driver = _driver()
    start = driver.index("Stale paste (track BW)")
    end = driver.index(
        'step("admin-stale-paste-cleared"')
    block = driver[start:end]
    assert "statusInViewport" in block
    assert "scrollIntoView" in block
    assert "window.innerHeight" in block
    step_block = driver[end:end + 1200]
    assert "state.statusInViewport" in step_block
