"""Track AW: keyboard task completion and accessibility tree.

The harness (scripts/rendered_proof.py) now walks the core loop
keyboard-only in the CI rendered gate and captures Chromium's
accessibility tree for the core pages. These deterministic tests
pin the classifiers: a missing task, a failed or skipped step,
a missing tree, an unnamed control, and duplicate accessible
names all fail without a browser.
"""

import importlib.util


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clean_task(module):
    return {"steps": [
        {"name": name, "ok": True, "detail": "ok", "focus": None}
        for name in module.TASK_STEPS]}


def test_task_defects_clean_run_passes():
    module = _harness()
    assert module.task_defects(_clean_task(module)) == []


def test_task_defects_missing_task_fails():
    module = _harness()
    assert module.task_defects(None) == [
        "keyboard task: did not run"]
    assert module.task_defects({"steps": []}) == [
        "keyboard task: did not run"]


def test_task_defects_failed_step_fails():
    module = _harness()
    task = _clean_task(module)
    for entry in task["steps"]:
        if entry["name"] == "add-column":
            entry["ok"] = False
            entry["detail"] = "focus stayed on the button"
    defects = module.task_defects(task)
    assert defects == [
        "keyboard task: step add-column failed: "
        "focus stayed on the button"]


def test_task_defects_skipped_step_fails():
    module = _harness()
    task = _clean_task(module)
    task["steps"] = [entry for entry in task["steps"]
                     if entry["name"] != "revoke-share-link"]
    assert module.task_defects(task) == [
        "keyboard task: step revoke-share-link never ran"]


def test_task_steps_cover_the_core_loop():
    module = _harness()
    for name in ("sign-in", "pick-template", "add-column",
                 "save-dataset", "pick-file", "read-run-result",
                 "create-share-link", "revoke-share-link"):
        assert name in module.TASK_STEPS


def _result(module, **overrides):
    result = {
        "page": "builder",
        "width": 1280,
        "viewport": "desktop",
        "fullTabs": True,
        "audit": {
            "scrollWidth": 1280,
            "innerWidth": 1280,
            "overflow": [],
            "interactive": [],
            "covered": [],
            "focusable": [],
            "blindSpots": [],
            "radioGroups": [],
            "bodyText": "",
        },
        "ax": [
            {"role": "button", "name": "Add column"},
            {"role": "textbox", "name": "Column 1 name"},
            {"role": "textbox", "name": "Column 2 name"},
        ],
        "tabs": [{
            "element": "a.skip-link [Skip to content]",
            "proofId": 0,
            "outlineStyle": "solid",
            "outlineWidth": "2px",
            "outlineColor": "rgb(0, 179, 166)",
            "boxShadow": "none",
            "background": "rgb(23, 30, 40)",
            "inViewport": True,
        }],
        "skip": {"href": "#main", "activeId": "main",
                 "hash": "#main"},
        "forced": {
            "matches": True,
            "buttonBorder": "solid 1px",
            "borderlessButtons": 0,
            "linkDecoration": "underline",
        },
        "forcedTabs": [],
        "motion": {"matches": True,
                   "transitionDuration": "1e-05s",
                   "maxDurationMs": 0.01},
        "print": {"navDisplay": "none",
                  "identityDisplay": "block", "qrWidth": None},
        "radio": None,
        "reverse": {"forward": [0], "backward": []},
        "qrDecode": None,
    }
    result.update(overrides)
    return result


def test_ax_unique_names_pass():
    module = _harness()
    assert module.classify(_result(module)) == []


def test_ax_missing_tree_fails():
    module = _harness()
    defects = module.classify(_result(module, ax=None))
    assert defects == [
        "builder @desktop: accessibility tree was not captured"]


def test_ax_unnamed_control_fails():
    module = _harness()
    result = _result(module, ax=[
        {"role": "button", "name": ""},
        {"role": "link", "name": "Home"},
    ])
    assert module.classify(result) == [
        "builder @desktop: button control has no "
        "accessible name"]


def test_ax_duplicate_names_fail():
    module = _harness()
    result = _result(module, ax=[
        {"role": "textbox", "name": "Column name"},
        {"role": "textbox", "name": "Column name"},
        {"role": "combobox", "name": "Column name"},
    ])
    defects = module.classify(result)
    assert len(defects) == 1
    assert "2 textbox controls share the accessible name" in \
        defects[0]


def test_ax_allowlist_is_count_bound(monkeypatch):
    module = _harness()
    result = _result(module, ax=[
        {"role": "button", "name": "Remove"},
        {"role": "button", "name": "Remove"},
        {"role": "button", "name": "Remove"},
    ])
    monkeypatch.setattr(module, "AX_DUPLICATE_ALLOWLIST", [{
        "page": "builder", "role": "button", "name": "Remove",
        "count": 2,
        "reason": "one per row; row context is the heading",
    }])
    # Three observed against a count-2 allowance still fails.
    assert len(module.classify(result)) == 1
    monkeypatch.setattr(module, "AX_DUPLICATE_ALLOWLIST", [{
        "page": "builder", "role": "button", "name": "Remove",
        "count": 3,
        "reason": "one per row; row context is the heading",
    }])
    assert module.classify(result) == []


def test_subset_flags_refused_in_ci():
    harness = open("scripts/rendered_proof.py").read()
    assert "subset flags are not allowed in CI" in harness


def test_ax_pages_cover_the_core_pages():
    module = _harness()
    assert module.AX_PAGES == [
        "landing", "builder", "dataset", "run", "share",
        "beta-accept", "pilot-data-terms"]


def test_driver_wires_task_and_ax():
    driver = open("scripts/rendered_proof_driver.js").read()
    for marker in ("keyboardTask", "axTree",
                   "Accessibility.getFullAXTree",
                   "Page.setInterceptFileChooserDialog",
                   "DOM.setFileInputFiles",
                   "taskUsername", "axPages"):
        assert marker in driver, marker
    harness = open("scripts/rendered_proof.py").read()
    for marker in ("task_defects(payload.get(\"task\"))",
                   "\"taskUsername\": \"proof-task\"",
                   "keyboard-proof.csv"):
        assert marker in harness, marker
