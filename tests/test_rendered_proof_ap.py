"""Track AP: rendered accessibility proof harness and its fixes.

The full proof (scripts/rendered_proof.py) needs a headless
Chromium and runs outside the suite; docs/rendered-proof-report.md
records a run. These tests pin the deterministic parts: defect
classification, the page inventory, and the CSS fixes the first
rendered run forced, so a regression fails here without a browser.
"""

import importlib.util
import re
from pathlib import Path

CSS = Path("static/style.css").read_text()


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(**overrides):
    result = {
        "page": "dataset",
        "width": 375,
        "audit": {
            "scrollWidth": 375,
            "innerWidth": 375,
            "overflow": [],
            "interactive": [],
        },
        "tabs": [{
            "element": "a.skip-link [Skip to content]",
            "outlineStyle": "solid",
            "outlineWidth": "2px",
            "boxShadow": "none",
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
        "motion": {"matches": True, "transitionDuration": "1e-05s",
                   "maxDurationMs": 0.01},
        "print": {"navDisplay": "none", "identityDisplay": "block",
                  "qrWidth": 132},
    }
    result.update(overrides)
    return result


def test_clean_audit_classifies_no_defects():
    # 1e-05s is the 0.01ms reduced-motion pattern, not motion.
    assert _harness().classify(_result()) == []


def test_classify_flags_overflow_and_small_targets():
    result = _result()
    result["audit"]["scrollWidth"] = 664
    result["audit"]["interactive"] = [
        {"element": "a.brand [DataWatch]", "kind": "control",
         "width": 120, "height": 30},
        {"element": "a [v1]", "kind": "inline-link",
         "width": 20, "height": 16},
        {"element": "button.btn [Save]", "kind": "control",
         "width": 90, "height": 44},
    ]
    defects = _harness().classify(result)
    assert any("horizontal overflow" in d for d in defects)
    assert any("a.brand" in d and "44px" in d for d in defects)
    assert any("[v1]" in d and "24px" in d for d in defects)
    assert not any("[Save]" in d for d in defects)


def test_classify_flags_focus_and_forced_colors_gaps():
    result = _result()
    result["tabs"] = [{
        "element": "a.brand [DataWatch]",
        "outlineStyle": "none",
        "outlineWidth": "0px",
        "boxShadow": "none",
        "inViewport": False,
    }]
    result["forced"]["buttonBorder"] = "none 0px"
    result["forced"]["linkDecoration"] = "none"
    defects = _harness().classify(result)
    assert any("not the skip link" in d for d in defects)
    assert any("no visible focus indicator" in d for d in defects)
    assert any("outside the viewport" in d for d in defects)
    assert any("lose their border in forced-colors" in d
               for d in defects)
    assert any("not underlined in forced-colors" in d for d in defects)


def test_classify_flags_print_and_motion_gaps():
    result = _result(page="run")
    result["print"] = {"navDisplay": "flex",
                       "identityDisplay": "none"}
    result["motion"] = {"matches": True,
                        "transitionDuration": "0.15s, 0s"}
    defects = _harness().classify(result)
    assert any("navigation prints" in d for d in defects)
    assert any("identity block hidden" in d for d in defects)
    assert any("transitions still run" in d for d in defects)


def test_page_inventory_covers_public_and_auth_pages():
    pages = _harness().page_inventory(3, 9, "tok", "expired")
    names = [p["name"] for p in pages]
    assert names == ["landing", "login", "checker", "share",
                     "dashboard",
                     "builder", "dataset", "run", "digest",
                     "not-found", "expired-share",
                     "empty-dashboard", "beta-accept",
                     "pilot-data-terms"]
    public = [p["name"] for p in pages
              if not p.get("auth") and not p.get("auth2")
              and not p.get("auth3")]
    assert public == ["landing", "login", "checker", "share",
                      "not-found", "expired-share",
                      "pilot-data-terms"]
    assert [p["name"] for p in pages if p.get("pdf")] == ["share", "run"]


def test_chart_svg_cannot_force_wide_layout():
    # The trend chart SVG is width=640; without this cap the
    # dataset page laid out 664px wide on a 375px phone.
    match = re.search(r"(?m)^main svg \{\n([^}]*)\}", CSS)
    assert match and "max-width: 100%" in match.group(1)


def test_tap_target_floors_from_rendered_proof():
    brand = re.search(r"(?m)^\.brand \{\n([^}]*)\}", CSS).group(1)
    assert "min-height: 44px" in brand
    summary = re.search(r"(?m)^summary \{\n([^}]*)\}", CSS).group(1)
    assert "padding-block: 0.625rem" in summary
    assert 'label:has(> input[type="checkbox"])' in CSS
    assert 'label:has(> input[type="radio"])' in CSS
    tag_remove = re.search(
        r"(?m)^\.tag-remove button \{\n([^}]*)\}", CSS).group(1)
    assert "min-height: 44px" in tag_remove
    foot = re.search(r"(?m)^\.foot a \{\n([^}]*)\}", CSS).group(1)
    assert "padding: 0.75rem 0.25rem" in foot
    assert "padding-block: 0.25rem" in CSS  # inline link hit area


def test_forced_colors_border_covers_borderless_buttons():
    forced = CSS.split("@media (forced-colors: active)", 1)[1]
    forced = forced.split("@media print", 1)[0]
    assert ".nav-logout," in forced
    assert ".tag-remove button {" in forced
    assert "border: 1px solid ButtonBorder" in forced


def test_harness_and_report_are_committed():
    for path in ("scripts/rendered_proof.py",
                 "scripts/rendered_proof_driver.js",
                 "scripts/rendered_proof_weasy.py",
                 "docs/rendered-proof-report.md"):
        assert Path(path).is_file(), path
    report = Path("docs/rendered-proof-report.md").read_text()
    assert "Honest engine limits" in report
    assert "375px" in report
    assert "—" not in report  # no em dashes in new prose
