"""Track DT: beta-accept harness proof.

The acceptance gate (track DP) shipped with accepted proof
accounts only, so the unaccepted path had no rendered
proof. The harness now seeds an acceptance-required
account, walks the gate keyboard-only (sign-in lands on
the gate, partial acceptance shows the error state with
its own traversal bound, both boxes ticked lands on the
dashboard), and audits beta-accept and pilot-data-terms
in the page inventory with tab bounds and
accessibility-tree labels.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BETA_STEPS = [
    "beta-accept-lands", "beta-partial-error",
    "beta-error-traversal", "beta-accept-both",
    "beta-accept-dashboard",
]


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof_dt", ROOT / "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(page, body):
    return {
        "page": page, "width": 1280, "viewport": "desktop",
        "audit": {
            "scrollWidth": 1280, "innerWidth": 1280,
            "overflow": [], "interactive": [], "covered": [],
            "bodyText": body,
        },
        "tabs": [{
            "element": "a.skip-link [Skip to content]",
            "outlineStyle": "solid", "outlineWidth": "2px",
            "outlineColor": "rgb(0, 179, 166)",
            "boxShadow": "none",
            "background": "rgb(23, 30, 40)",
            "inViewport": True,
        }],
        "skip": {"href": "#main", "activeId": "main",
                 "hash": "#main"},
        "forced": {
            "matches": True, "buttonBorder": "solid 1px",
            "borderlessButtons": 0,
            "linkDecoration": "underline",
        },
        "forcedTabs": [],
        "motion": {"matches": True,
                   "transitionDuration": "1e-05s",
                   "maxDurationMs": 0.01},
        "print": {"navDisplay": "none",
                  "identityDisplay": "block", "qrWidth": 132},
        "ax": [],
    }


def test_inventory_bounds_and_ax_labels():
    harness = _harness()
    pages = {p["name"]: p
             for p in harness.page_inventory(3, 9, "tok", "exp")}
    assert pages["beta-accept"]["path"] == "/beta-accept"
    assert pages["beta-accept"].get("auth3")
    assert pages["pilot-data-terms"]["path"] == \
        "/pilot-data-terms"
    for name in ("beta-accept", "pilot-data-terms"):
        assert pages[name]["viewports"] == ["desktop", "small"]
        assert name in harness.TAB_STOP_BOUNDS
        assert name in harness.AX_PAGES
    # Bounds stay tight enough to catch page growth: the
    # gate is two checkboxes and a submit inside the
    # standard chrome, the terms page is prose and links.
    assert harness.TAB_STOP_BOUNDS["beta-accept"] <= 26
    assert harness.TAB_STOP_BOUNDS["pilot-data-terms"] <= 16


def test_classify_identity_markers_for_beta_pages():
    harness = _harness()
    wrong = harness.classify(
        _result("beta-accept", "Your datasets"))
    assert any("Before your first dataset" in d for d in wrong)
    right = harness.classify(_result(
        "beta-accept", "Before your first dataset"))
    assert right == []
    wrong = harness.classify(
        _result("pilot-data-terms", "Privacy"))
    assert any("synthetic or anonymized" in d for d in wrong)
    right = harness.classify(_result(
        "pilot-data-terms",
        "pilot accounts must use synthetic or anonymized "
        "files only"))
    assert right == []


def test_beta_steps_required_in_recovery():
    harness = _harness()
    for name in BETA_STEPS:
        assert name in harness.RECOVERY_STEPS
    missing = harness.recovery_defects({"steps": [
        {"name": "wrong-password", "ok": True,
         "detail": ""}]})
    for name in BETA_STEPS:
        assert any(name in d for d in missing)
    complete = {"steps": [
        {"name": name, "ok": True, "detail": ""}
        for name in harness.RECOVERY_STEPS]}
    assert harness.recovery_defects(complete) == []


def test_beta_partial_error_crisis_bound():
    harness = _harness()
    low, bound = harness.CRISIS_BOUNDS["beta-partial-error"]
    assert 0 < low <= bound <= 23
    assert "Accept and continue" in \
        harness.CRISIS_REQUIRED["beta-partial-error"]
    crisis = []
    for name, (floor, ceiling) in harness.CRISIS_BOUNDS.items():
        stops = (floor + ceiling) // 2
        forward = list(range(stops))
        crisis.append({
            "name": name, "tabStops": stops,
            "elements": list(
                harness.CRISIS_REQUIRED.get(name, [])),
            "reverse": {
                "forward": forward,
                "backward": forward[-2::-1],
            },
        })
    assert harness.crisis_defects({"crisis": crisis}) == []
    dropped = [c for c in crisis
               if c["name"] != "beta-partial-error"]
    defects = harness.crisis_defects({"crisis": dropped})
    assert any("beta-partial-error" in d for d in defects)


def test_seed_unaccepted_account_is_blocked(tmp_path):
    import pilot
    import store

    harness = _harness()
    db_path = str(tmp_path / "proof.db")
    # conftest auto-accepts fixture users (track DR); the
    # harness subprocess has no conftest, so opt out here
    # to seed exactly what CI seeds.
    store._test_skip_beta_accept = True
    try:
        harness.seed(db_path, "proof-password-dt")
    finally:
        store._test_skip_beta_accept = False
    unaccepted = store.get_user(db_path, "proof-unaccepted")
    assert unaccepted is not None
    state = pilot.beta_acceptance_state(
        db_path, unaccepted["id"], "proof-unaccepted",
        created_at=unaccepted.get("created_at"))
    assert state["blocked"] is True
    assert state["accepted"] is False
    second = store.get_user(db_path, "proof-unaccepted-2")
    second_state = pilot.beta_acceptance_state(
        db_path, second["id"], "proof-unaccepted-2",
        created_at=second.get("created_at"))
    assert second_state["blocked"] is True
    owner = store.get_user(db_path, "proof-owner")
    owner_state = pilot.beta_acceptance_state(
        db_path, owner["id"], "proof-owner",
        created_at=owner.get("created_at"))
    assert owner_state["blocked"] is False


def test_driver_walks_gate_keyboard_only():
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    for name in BETA_STEPS:
        assert f'step("{name}"' in driver
    assert "config.unacceptedUsername" in driver
    assert '"beta-partial-error"' in driver
    assert "Tick both boxes" in driver
    assert 'el.name === "accept_beta"' in driver
    assert 'el.name === "accept_limits"' in driver
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    assert '"unacceptedUsername": "proof-unaccepted"' in proof
    assert "mark_beta_acceptance_required" in proof


def test_partial_acceptance_preserves_ticked_box(tmp_path):
    from app import create_app

    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post("/register", data={
        "username": "partial", "password": "password123",
        "_test_no_beta_accept": "1"}, follow_redirects=True)
    resp = client.post("/beta-accept",
                       data={"accept_beta": "1", "next": "/"})
    assert resp.status_code == 400
    body = resp.get_data(as_text=True)
    assert "Tick both boxes" in body
    # Error summary takes focus via the shared app.js
    # pattern, and the ticked box stays ticked so only
    # the missing acceptance needs attention.
    assert 'id="error-summary"' in body
    assert 'tabindex="-1"' in body
    beta = body.split('name="accept_beta"')[1].split(">")[0]
    limits = body.split('name="accept_limits"')[1].split(">")[0]
    assert "checked" in beta
    assert "checked" not in limits
    assert 'aria-invalid="true"' in limits
    assert 'aria-describedby="error-summary"' in limits
    assert "aria-invalid" not in beta
