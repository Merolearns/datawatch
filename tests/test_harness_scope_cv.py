"""Track CV: displacement steps scoped to main thread.

The second seeded conversation (track CS) puts its
restore buttons after the main note box in tab order,
so unscoped tabbing restored the second thread's
version and the typed main text was never parked.
The driver now scopes the displacement and stale
paste predicates to the main section heading.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_displacement_scoped_to_main_section():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert "inMainSection" in driver
    assert '"Proof support thread"' in driver
    start = driver.index("Admin displacement")
    end = driver.index("admin-stale-paste-cleared")
    block = driver[start:end]
    # Reply box, note box, restore button, preserve
    # summary, carry field, and reply box again: every
    # tab search in the block carries the scope.
    assert block.count("inMainSection") >= 7
    # Six scoped searches plus the logout search;
    # the scope definition is the seventh mention.
    assert block.count("tabUntil") == \
        block.count("inMainSection")
