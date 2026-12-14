"""Track AZ: keyboard failure recovery, reverse traversal, bounds.

The harness walks the messy paths keyboard-only in the CI
rendered gate: wrong password, builder validation error,
failed check acknowledged, session expiry with draft restore.
These deterministic tests pin the classifiers and the product
surfaces the scripts depend on: error summaries that take
focus and link to the field, a focusable acknowledgements
heading, and no stale Acknowledge offer after acknowledging.
"""

import importlib.util


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clean_recovery(module):
    return {"steps": [
        {"name": name, "ok": True, "detail": "ok", "focus": None}
        for name in module.RECOVERY_STEPS]}


def test_recovery_defects_clean_run_passes():
    module = _harness()
    assert module.recovery_defects(_clean_recovery(module)) == []


def test_recovery_defects_missing_run_fails():
    module = _harness()
    assert module.recovery_defects(None) == [
        "keyboard recovery: did not run"]
    assert module.recovery_defects({"steps": []}) == [
        "keyboard recovery: did not run"]


def test_recovery_defects_failed_and_skipped_steps_fail():
    module = _harness()
    recovery = _clean_recovery(module)
    recovery["steps"] = [
        entry for entry in recovery["steps"]
        if entry["name"] != "restore-draft"]
    for entry in recovery["steps"]:
        if entry["name"] == "wrong-password":
            entry["ok"] = False
            entry["detail"] = "focus stayed at page top"
    defects = module.recovery_defects(recovery)
    assert defects == [
        "keyboard recovery: step wrong-password failed: "
        "focus stayed at page top",
        "keyboard recovery: step restore-draft never ran",
    ]


def test_recovery_steps_cover_the_failure_paths():
    module = _harness()
    for name in ("wrong-password", "error-summary-link",
                 "builder-duplicate-column",
                 "error-link-to-field", "acknowledge-warning",
                 "session-expired", "restore-draft"):
        assert name in module.RECOVERY_STEPS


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
        "ax": [{"role": "button", "name": "Add column"}],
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
        "reverse": {"forward": [0, 1, 2, 3],
                    "backward": [2, 1, 0]},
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
        "qrDecode": None,
    }
    result.update(overrides)
    return result


def test_reverse_traversal_exact_mirror_passes():
    module = _harness()
    assert module.classify(_result(module)) == []


def test_reverse_traversal_missing_fails():
    module = _harness()
    defects = module.classify(_result(module, reverse=None))
    assert defects == [
        "builder @desktop: Shift+Tab reverse traversal "
        "did not run"]


def test_reverse_traversal_wrong_order_fails():
    module = _harness()
    result = _result(module, reverse={
        "forward": [0, 1, 2, 3], "backward": [1, 2, 0]})
    defects = module.classify(result)
    assert len(defects) == 1
    assert "does not reverse the forward stops" in defects[0]


def test_tab_stop_bound_exceeded_fails():
    module = _harness()
    stop = _result(module)["tabs"][0]
    tabs = [dict(stop, proofId=i)
            for i in range(module.TAB_STOP_BOUNDS["builder"] + 1)]
    # Keep traversal completeness quiet: no focusable inventory.
    defects = module.classify(_result(module, tabs=tabs))
    assert len(defects) == 1
    assert "exceeds the recorded bound" in defects[0]


def test_tab_stop_bound_missing_for_page_fails():
    module = _harness()
    result = _result(module, page="digest")
    result["ax"] = None
    import copy
    bounds = copy.deepcopy(module.TAB_STOP_BOUNDS)
    del bounds["digest"]
    original = module.TAB_STOP_BOUNDS
    module.TAB_STOP_BOUNDS = bounds
    try:
        defects = module.classify(result)
    finally:
        module.TAB_STOP_BOUNDS = original
    assert defects == [
        "digest @desktop: no tab-stop bound recorded for "
        "this page; add one to TAB_STOP_BOUNDS"]


def test_every_audited_page_has_a_bound():
    module = _harness()
    pages = module.page_inventory(1, 2, "tok", "exp")
    for page in pages:
        assert page["name"] in module.TAB_STOP_BOUNDS, page


def test_error_summaries_take_focus_and_link_to_field():
    builder = open("templates/dataset_new.html").read()
    assert 'id="error-summary"' in builder
    assert "autofocus" in builder
    assert 'href="#{{ error_target }}"' in builder
    assert 'id="col-name-{{ col_index }}"' in builder
    auth = open("templates/auth.html").read()
    assert 'id="error-summary"' in auth
    assert "autofocus" in auth
    assert "#{{ 'password' if mode == 'login'" in auth
    # Username survives a wrong password.
    assert 'value="{{ username or \'\' }}"' in auth
    # Autofocus does not fire on a section; app.js focuses it.
    app_js = open("static/app.js").read()
    assert 'getElementById("error-summary")' in app_js
    assert "summary.focus()" in app_js


def test_acknowledgements_heading_is_focusable():
    dataset = open("templates/dataset.html").read()
    assert ('<h2 id="warning-acknowledgements" '
            'tabindex="-1">') in dataset


def test_draft_restore_returns_focus_to_form():
    script = open("static/builder-draft.js").read()
    assert "focusFormStart" in script
    assert script.count("focusFormStart();") == 2


def test_driver_wires_recovery_and_reverse():
    driver = open("scripts/rendered_proof_driver.js").read()
    for marker in ("keyboardRecovery", "pressShiftTab",
                   "Network.clearBrowserCookies",
                   "Restore draft", "error-summary",
                   "recoveryDatasetId", "recoveryRunId"):
        assert marker in driver, marker
    harness = open("scripts/rendered_proof.py").read()
    for marker in ("recovery_defects(payload.get(\"recovery\"))",
                   "TAB_STOP_BOUNDS", "REVERSE_PAGES",
                   "Recovery orders"):
        assert marker in harness, marker


def test_acknowledged_group_not_offered_again(tmp_path, monkeypatch):
    """After acknowledging, the dataset page shows the badge,
    not a second Acknowledge button for the same warning."""
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    import monitor
    import store
    from app import create_app

    app = create_app(db_path=str(tmp_path / "t.db"))
    db = app.config["DB_PATH"]
    store.init_db(db)
    user_id = store.create_user(db, "az-owner", "x" * 60)
    dataset_id = store.create_dataset(db, user_id, "AZ", {
        "name": "az",
        "columns": [
            {"name": "status", "type": "string",
             "required": True, "severity": "warning",
             "allowed": ["pending", "paid"]},
        ]})
    dataset = store.get_dataset(db, dataset_id)
    run_id, _ = monitor.execute_run(
        db, dataset, "status\nshipped\n", "az.csv")
    _run, groups, _trunc = store.latest_warning_groups(
        db, dataset_id)
    assert groups and groups[0]["acknowledged"] is False
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, user_id, run_id=run_id,
        column_name="status", rule="allowed", value="shipped",
        scope="until_contract_change")
    assert error is None and ack_id
    _run, groups, _trunc = store.latest_warning_groups(
        db, dataset_id)
    assert groups[0]["acknowledged"] is True
