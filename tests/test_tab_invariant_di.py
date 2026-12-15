"""Track DI: post-restore tab invariant.

CI reported 75 post-restore tab stops inside the
65-77 bound, so the failing clause was the equality
invariant: a named held-text version parked by
earlier steps adds its restore and discard stops
after the restores. The invariant now accounts two
stops per held parked version counted by name in
both restore steps, and the detail names pre, post,
and held counts. Bounds unchanged.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_post_restore_invariant_accounts_held_delta():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert "heldParkedVersions" in driver
    assert "adminTabs.length + 2 * heldParkedVersions" \
        in driver
    assert "postTabs.length === adminTabs.length" \
        not in driver
    # Held versions counted by name in both steps.
    assert driver.count("heldParkedVersions +=") == 2
    # Diagnostics name pre, post, and held counts.
    assert '"pre " + adminTabs.length' in driver
    assert '" post " + postTabs.length' in driver
    assert '" held-parked " + heldParkedVersions' \
        in driver
    # Bounds unchanged.
    assert "postTabs.length >= 65" in driver
    assert "postTabs.length <= 77" in driver
