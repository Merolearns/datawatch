"""Track AV: radio arrow keys, blind-spot guard, PDF positions.

Deterministic pins for the harness extensions: classify rules
for the radio exercise sequence and inventory blind spots, the
allowlist matching, position assertions inside the page box,
and the stdlib position extractor's matrix tracking. The live
proof itself runs in CI through test_rendered_ci_aq.py's gate.
"""

import importlib.util
import zlib
from pathlib import Path


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pdf_text_module():
    spec = importlib.util.spec_from_file_location(
        "pdf_text", "scripts/pdf_text.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(**overrides):
    result = {
        "page": "dataset",
        "width": 1280,
        "viewport": "desktop",
        "ax": [{"role": "button", "name": "Save"}],
        "fullTabs": True,
        "audit": {
            "scrollWidth": 1280,
            "innerWidth": 1280,
            "overflow": [],
            "interactive": [],
            "covered": [],
            "focusable": [
                {"id": 0, "element": "a.skip-link [Skip]",
                 "tabbable": True, "reason": None},
                {"id": 1, "element": "input[type=radio]",
                 "tabbable": True, "reason": None},
            ],
            "blindSpots": [],
            "radioGroups": [{"name": "retention_mode",
                             "options": 3}],
        },
        "tabs": [
            {"element": "a.skip-link [Skip]", "proofId": 0,
             "outlineStyle": "solid", "outlineWidth": "2px",
             "outlineColor": "rgb(0, 179, 166)",
             "boxShadow": "none",
             "background": "rgb(23, 30, 40)", "inViewport": True},
            {"element": "input[type=radio]", "proofId": 1,
             "outlineStyle": "solid", "outlineWidth": "2px",
             "outlineColor": "rgb(0, 179, 166)",
             "boxShadow": "none",
             "background": "rgb(23, 30, 40)", "inViewport": True},
        ],
        "radio": {"totalGroups": 1, "groups": [{
            "name": "retention_mode",
            "options": 3,
            "startIndex": 0,
            "steps": [
                {"key": "focus", "focusIndex": 0,
                 "focusChecked": True},
                {"key": "ArrowDown", "focusIndex": 1,
                 "focusChecked": True},
                {"key": "ArrowDown", "focusIndex": 2,
                 "focusChecked": True},
                {"key": "ArrowDown", "focusIndex": 0,
                 "focusChecked": True},
                {"key": "ArrowUp", "focusIndex": 2,
                 "focusChecked": True},
                {"key": "ArrowDown", "focusIndex": 0,
                 "focusChecked": True},
                {"key": "ArrowRight", "focusIndex": 1,
                 "focusChecked": True},
                {"key": "ArrowLeft", "focusIndex": 0,
                 "focusChecked": True},
            ],
        }]},
        "reverse": {"forward": [0, 1], "backward": [0]},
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


def test_radio_exercise_clean_cycle_and_wrap():
    assert _harness().classify(_result()) == []


def test_classify_flags_radio_wrap_and_unchecked_focus():
    result = _result()
    # ArrowDown from the last option stays instead of wrapping.
    result["radio"]["groups"][0]["steps"][3]["focusIndex"] = 2
    defects = _harness().classify(result)
    assert any("retention_mode" in d and "wrap" in d
               for d in defects)
    result = _result()
    result["radio"]["groups"][0]["steps"][1]["focusChecked"] = False
    defects = _harness().classify(result)
    assert any("without checking" in d for d in defects)


def test_classify_flags_missing_radio_exercise():
    result = _result(radio=None)
    defects = _harness().classify(result)
    assert any("arrow-key exercise did not run" in d
               for d in defects)
    result = _result(radio={"totalGroups": 1, "groups": []})
    defects = _harness().classify(result)
    assert any("was not arrow-key exercised" in d for d in defects)
    # Cap truncation and unnamed radios are defects, not silence.
    result = _result()
    result["radio"]["totalGroups"] = 11
    defects = _harness().classify(result)
    assert any("silently truncate" in d for d in defects)
    result = _result()
    result["audit"]["radioGroups"] = [{"name": "", "options": 1}]
    defects = _harness().classify(result)
    assert any("without a name" in d for d in defects)
    # Capped viewports do not claim the exercise.
    result = _result(radio=None, fullTabs=False)
    defects = _harness().classify(result)
    assert not any("arrow-key" in d for d in defects)


def test_classify_flags_blind_spots_unless_allowlisted():
    harness = _harness()
    result = _result()
    result["audit"]["blindSpots"] = [
        {"kind": "canvas", "element": "canvas#trend"},
        {"kind": "iframe", "element": "iframe src=/embed"},
        {"kind": "shadow-dom", "element": "x-widget"},
        {"kind": "script-injected-interactive",
         "element": "button [Add row]"},
        {"kind": "aria-role-not-inventoried",
         "element": "div [Menu]"},
    ]
    defects = harness.classify(result)
    blind = [d for d in defects if "blind spot" in d]
    assert len(blind) == 5
    # Allowlisting one with a reason clears only that one; an
    # entry without a reason never matches.
    harness.BLIND_SPOT_ALLOWLIST = [
        {"page": "dataset", "kind": "canvas",
         "match": "canvas#trend",
         "reason": "decorative; table beside it is inventoried"},
        {"page": "dataset", "kind": "iframe",
         "match": "iframe", "reason": ""},
        # Substring match must not swallow a different element.
        {"page": "dataset", "kind": "shadow-dom",
         "match": "x-wid",
         "reason": "a substring entry must never match"},
    ]
    defects = harness.classify(result)
    blind = [d for d in defects if "blind spot" in d]
    assert len(blind) == 4
    assert not any("canvas#trend" in d for d in blind)


def _pages(runs, box=(0, 0, 612, 792)):
    return [{"mediabox": list(box), "runs": runs}]


def test_position_defects_inside_outside_and_missing():
    harness = _harness()
    runs = [
        {"text": "Weekly client ", "x": 42.0, "y": 700.0},
        {"text": "orders", "x": 180.0, "y": 700.0},
        {"text": "Verification code DW-AAAA-BBBB",
         "x": 42.0, "y": 660.0},
    ]
    assert harness.position_defects(
        "chromium run", _pages(runs),
        ["Weekly client orders", "DW-AAAA-BBBB"]) == []
    # Same text placed off the page fails on visibility even
    # though text extraction would find it.
    runs[1]["x"] = 900.0
    defects = harness.position_defects(
        "chromium run", _pages(runs), ["Weekly client orders"])
    assert any("outside the page box" in d for d in defects)
    defects = harness.position_defects(
        "weasy share", _pages(runs), ["Share link"])
    assert any("no positioned text run" in d for d in defects)
    defects = harness.position_defects(
        "weasy share",
        [{"mediabox": None, "runs": runs}],
        ["Weekly client orders"])
    assert any("no MediaBox" in d for d in defects)
    # A middle run off-page fails even with endpoints inside.
    runs = [
        {"text": "Weekly ", "x": 42.0, "y": 700.0},
        {"text": "client ", "x": 900.0, "y": 700.0},
        {"text": "orders", "x": 180.0, "y": 700.0},
    ]
    defects = harness.position_defects(
        "chromium run", _pages(runs), ["Weekly client orders"])
    assert any("outside the page box" in d for d in defects)


def _positioned_pdf():
    """Chromium-shaped PDF: cm flip/scale, Tm, Td, q/Q stack."""
    text = "Hi"
    cmap = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\nbegincmap\n"
        "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        f"{len(text)} beginbfchar\n"
        + "".join(
            f"<{i:04X}> <{ord(ch):04X}>\n"
            for i, ch in enumerate(text))
        + "endbfchar\nendcmap\nend\nend"
    ).encode()
    content = (
        # Outer flip like Chromium: 0.24 scale, y flipped.
        "0.24 0 0 -0.24 0 792 cm\n"
        "q 3.125 0 0 3.125 0 0 cm\n"
        "BT /F4 12 Tf 1 0 0 -1 100 200 Tm <0000> Tj "
        "50 0 Td <0001> Tj ET\n"
        "Q\n"
        # After Q the 3.125 scale is gone.
        "BT /F4 12 Tf 1 0 0 -1 100 200 Tm <0000> Tj ET\n"
    ).encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F4 4 0 R >> >> "
        b"/Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Test "
        b"/Encoding /Identity-H /ToUnicode 6 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\n"
        b"endstream" % (len(zlib.compress(content)),
                         zlib.compress(content)),
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\n"
        b"endstream" % (len(zlib.compress(cmap)),
                         zlib.compress(cmap)),
    ]
    out = [b"%PDF-1.4\n"]
    for i, body in enumerate(objects, start=1):
        out.append(b"%d 0 obj\n%s\nendobj\n" % (i, body))
    return b"".join(out)


def test_extract_positions_matrix_tracking():
    pages = _pdf_text_module().extract_positions(_positioned_pdf())
    assert len(pages) == 1
    assert pages[0]["mediabox"] == [0.0, 0.0, 612.0, 792.0]
    runs = pages[0]["runs"]
    assert [run["text"] for run in runs] == ["H", "i", "H"]
    # Net scale 0.24 * 3.125 = 0.75; y flips from 792.
    assert runs[0]["x"] == 75.0 and runs[0]["y"] == 642.0
    # Td advances 50 text units: 150 * 0.75 = 112.5.
    assert runs[1]["x"] == 112.5 and runs[1]["y"] == 642.0
    # Q restored the outer transform only: 100 * 0.24 = 24.
    assert runs[2]["x"] == 24.0 and runs[2]["y"] == 744.0


def test_driver_wiring_radio_blindspots_observer():
    driver = Path("scripts/rendered_proof_driver.js").read_text()
    assert "ArrowDown" in driver and "ArrowUp" in driver
    assert "radioExercise" in driver
    assert "blindSpots" in driver and "shadowRoot" in driver
    assert "addScriptToEvaluateOnNewDocument" in driver
    assert "__proofInjected" in driver
    assert "—" not in driver  # no em dashes in new prose
    harness = Path("scripts/rendered_proof.py").read_text()
    assert "BLIND_SPOT_ALLOWLIST" in harness
    assert "position_defects" in harness
    assert "—" not in harness
