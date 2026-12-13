"""Track AQ: rendered proof in CI plus extended coverage.

The harness (scripts/rendered_proof.py) now runs inside the test
suite when a browser is available and the environment asks for it:
GitHub-hosted runners set CI=true and ship Chrome and Node, so the
existing ci workflow fails the build on rendered defects with no
workflow-file edit (the push PAT lacks the Workflows permission;
docs/rendered-proof-ci.md carries the dedicated job snippet with
artifact upload for a web-UI add). Locally the gate is opt-in via
DATAWATCH_RENDERED_CI=1 so the suite stays fast, and
DATAWATCH_SKIP_RENDERED=1 always skips.

Deterministic tests pin the viewport matrix, the error/empty-state
pages, hit-testing and focus-contrast classification, and the
contrast math, so those regressions fail without a browser.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(**overrides):
    result = {
        "page": "dataset",
        "width": 320,
        "viewport": "small",
        "audit": {
            "scrollWidth": 320,
            "innerWidth": 320,
            "overflow": [],
            "interactive": [],
            "covered": [],
        },
        "tabs": [{
            "element": "a.skip-link [Skip to content]",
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
        "motion": {"matches": True, "transitionDuration": "1e-05s",
                   "maxDurationMs": 0.01},
        "print": {"navDisplay": "none", "identityDisplay": "block",
                  "qrWidth": 132},
    }
    result.update(overrides)
    return result


def test_viewport_matrix_covers_small_landscape_and_zoom():
    viewports = _harness().VIEWPORTS
    labels = [v["label"] for v in viewports]
    assert labels == ["desktop", "phone", "small", "landscape",
                      "zoom200"]
    by_label = {v["label"]: v for v in viewports}
    assert by_label["small"]["width"] == 320
    assert by_label["landscape"]["width"] > \
        by_label["landscape"]["height"]
    # 200% zoom on a 1280px screen lays out at 640 CSS px.
    assert by_label["zoom200"]["width"] == 640
    # Runtime bound: full Tab traversal only on two viewports.
    assert [v["label"] for v in viewports if v.get("fullTabs")] == \
        ["desktop", "phone"]


def test_page_inventory_includes_error_and_empty_states():
    pages = _harness().page_inventory(3, 9, "tok", "expired-tok")
    by_name = {p["name"]: p for p in pages}
    assert by_name["not-found"]["path"] == "/no-such-page-proof"
    assert by_name["expired-share"]["path"] == "/share/expired-tok"
    assert by_name["empty-dashboard"].get("auth2")
    for name in ("not-found", "expired-share", "empty-dashboard"):
        assert by_name[name]["viewports"] == ["desktop", "small"]


def test_classify_flags_covered_primary_control():
    result = _result()
    result["audit"]["covered"] = [{
        "element": "button.btn [Save dataset]",
        "hit": "header.topbar",
    }]
    defects = _harness().classify(result)
    assert any("covered at its center" in d and "header.topbar" in d
               for d in defects)


def test_classify_flags_low_focus_contrast():
    result = _result()
    # Near-background outline: present but effectively invisible.
    result["tabs"][0]["outlineColor"] = "rgb(38, 48, 61)"
    defects = _harness().classify(result)
    assert any("focus indicator" in d and "3:1" in d
               for d in defects)
    # The brand aqua ring on the dark background passes.
    assert _harness().classify(_result()) == []


def test_contrast_ratio_math():
    harness = _harness()
    assert harness.contrast_ratio(
        "rgb(0, 0, 0)", "rgb(255, 255, 255)") == pytest.approx(
            21.0, abs=0.1)
    assert harness.contrast_ratio(
        "rgb(255, 255, 255)", "rgb(255, 255, 255)") == \
        pytest.approx(1.0, abs=0.01)
    # Alpha composites over the background before measuring.
    half = harness.contrast_ratio(
        "rgba(0, 0, 0, 0.5)", "rgb(255, 255, 255)")
    assert 3.5 < half < 4.5
    # Box-shadow strings carry the color first.
    assert harness.contrast_ratio(
        "rgb(0, 179, 166) 0px 0px 0px 3px",
        "rgb(23, 30, 40)") > 3.0
    assert harness.contrast_ratio("Highlight", "Canvas") is None


def _rendered_gate():
    if os.environ.get("DATAWATCH_SKIP_RENDERED") == "1":
        # In CI the skip is honored only when a dedicated job runs
        # the proof instead; a bare skip must not green the build.
        if os.environ.get("CI") == "true" and \
                os.environ.get("DATAWATCH_RENDERED_ELSEWHERE") != "1":
            return None
        return "DATAWATCH_SKIP_RENDERED=1"
    if os.environ.get("DATAWATCH_RENDERED_CI") != "1" and \
            os.environ.get("CI") != "true":
        return "opt-in locally: set DATAWATCH_RENDERED_CI=1"
    return None


def _rendered_missing():
    """In CI a missing browser must fail, never silently skip."""
    if _harness().find_browser() is None:
        return "no headless Chromium found"
    if shutil.which("node") is None:
        return "node is required for the CDP driver"
    return None


def test_rendered_proof_gate(tmp_path):
    """Run the full rendered proof; defects fail the build.

    On GitHub-hosted runners this executes inside the existing ci
    workflow. The JSON summary and report land in the test tmp dir;
    defect lines are in the failure message either way.
    """
    reason = _rendered_gate()
    if reason:
        pytest.skip(reason)
    missing = _rendered_missing()
    assert not missing, (
        f"rendered proof cannot run: {missing}; refusing to "
        "silently skip in CI (set DATAWATCH_SKIP_RENDERED=1 to "
        "skip deliberately)")
    out_dir = tmp_path / "rendered"
    done = subprocess.run(
        [sys.executable, "scripts/rendered_proof.py",
         "--out-dir", str(out_dir),
         "--report", str(out_dir / "report.md"),
         "--json-out", str(out_dir / "summary.json"),
         "--skip-weasy"],
        capture_output=True, text=True, timeout=900)
    summary_path = out_dir / "summary.json"
    assert summary_path.is_file(), (
        "rendered proof produced no summary; stderr tail: "
        + done.stderr.strip()[-2000:])
    summary = json.loads(summary_path.read_text())
    harness = _harness()
    expected = sum(
        len(page.get("viewports") or harness.VIEWPORTS)
        for page in harness.page_inventory(1, 1, "t", "e"))
    assert summary["pages"] == expected, (
        f"audited {summary['pages']} combos, expected {expected}")
    assert not summary["defects"], (
        "rendered defects:\n" + "\n".join(summary["defects"]))
    assert done.returncode == 0


def test_ci_snippet_doc_present():
    doc = Path("docs/rendered-proof-ci.md").read_text()
    assert "rendered" in doc
    assert "upload-artifact" in doc
    assert "—" not in doc  # no em dashes in new prose
