"""Track JF: threads-uiux state matrix, invariants, critique.

Pins the frozen matrix doc against the harness it describes
(so the doc cannot drift from the gate), the two non-pixel
invariants added with it (clipped text, text contrast at or
above WCAG AA), and the token discipline the report asks for
(single-sourced palette, no gradient, no WebGL in console).
"""

import importlib.util
import re
from pathlib import Path


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(audit_overrides):
    audit = {
        "scrollWidth": 320,
        "innerWidth": 320,
        "overflow": [],
        "interactive": [],
        "covered": [],
    }
    audit.update(audit_overrides)
    return {
        "page": "dataset",
        "width": 320,
        "viewport": "small",
        "audit": audit,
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


def test_state_matrix_doc_matches_harness():
    doc = Path("docs/uiux-state-matrix.md").read_text()
    harness = _harness()
    for viewport in harness.VIEWPORTS:
        assert str(viewport["width"]) in doc, viewport["label"]
    pages = harness.page_inventory(1, 2, "tok", "expired")
    for page in pages:
        assert page["name"] in doc, page["name"]
    for phrase in ("clipped text", "4.5:1", "critique",
                   "reviewer who did not author", "60",
                   "forced-colors", "print", "Gaps"):
        assert phrase in doc, phrase
    assert "\u2014" not in doc


def test_classify_flags_clipped_text_and_low_contrast():
    harness = _harness()
    defects = harness.classify(_result({
        "clippedText": [{
            "element": "p.note [Weekly client orders]",
            "axis": "x", "scrollWidth": 480, "clientWidth": 320,
            "scrollHeight": 20, "clientHeight": 20,
        }],
        "textContrast": [{
            # Muted gray on dark slate, well under AA.
            "element": "p.muted [hint]",
            "color": "rgb(90, 100, 110)",
            "layers": ["rgb(23, 30, 40)"],
            "fontSize": 14, "fontWeight": 400,
        }, {
            # Same pairing as large text still fails 3:1.
            "element": "h2.muted [heading]",
            "color": "rgb(90, 100, 110)",
            "layers": ["rgb(23, 30, 40)"],
            "fontSize": 28, "fontWeight": 700,
        }],
    }))
    assert any("text clipped on the x axis" in d for d in defects)
    assert any("minimum 4.5:1" in d for d in defects)
    assert any("minimum 3.0:1" in d for d in defects)
    incomplete = harness.classify(_result({
        "clippedTruncated": 2,
        "contrastTruncated": 1,
        "contrastSkippedBackground": 3,
    }))
    assert sum("audit incomplete" in d for d in incomplete) == 3


def test_classify_passes_aa_text_and_composites_layers():
    harness = _harness()
    defects = harness.classify(_result({
        "clippedText": [],
        "textContrast": [{
            # Button ink on the Tropical Aqua button token.
            "element": "button.btn-primary [Check file]",
            "color": "rgb(255, 255, 255)",
            "layers": ["rgb(0, 126, 122)"],
            "fontSize": 16, "fontWeight": 600,
        }, {
            # Semi-transparent surface over the page background
            # composites instead of being judged on either alone.
            "element": "p [body]",
            "color": "rgb(232, 255, 251)",
            "layers": ["rgba(38, 48, 61, 0.5)",
                       "rgb(23, 30, 40)"],
            "fontSize": 16, "fontWeight": 400,
        }, {
            # Unparseable colors are skipped, never guessed.
            "element": "p [odd]",
            "color": "currentColor",
            "layers": ["rgb(23, 30, 40)"],
            "fontSize": 16, "fontWeight": 400,
        }],
    }))
    assert defects == []
    # Compositing order is pinned: innermost layer first over
    # the canvas, and ancestor opacity blends toward it.
    layered = {"color": "rgb(255, 255, 255)",
               "layers": ["rgba(0, 0, 0, 0.5)",
                          "rgb(255, 255, 255)"]}
    reversed_layers = {"color": "rgb(255, 255, 255)",
                       "layers": list(reversed(layered["layers"]))}
    assert harness._text_contrast(layered) > \
        harness._text_contrast(reversed_layers)
    faded = dict(layered, layers=["rgb(0, 0, 0)"], opacity=0.5)
    solid = dict(layered, layers=["rgb(0, 0, 0)"])
    assert harness._text_contrast(faded) < \
        harness._text_contrast(solid)


def test_tokens_single_sourced_no_gradient_no_webgl():
    css = Path("static/style.css").read_text()
    assert css.count("--button: #007e7a") == 1
    assert "gradient" not in css
    for path in ("static/app.js", "static/builder-draft.js",
                 "templates/base.html", "templates/landing.html",
                 "templates/dashboard.html"):
        text = Path(path).read_text().lower()
        assert "webgl" not in text, path
        assert "gradient" not in text, path
    # The seeded long-name case stays at least 60 characters.
    harness = _harness()
    source = Path("scripts/rendered_proof.py").read_text()
    assert "63 characters" in source
    assert harness.STATE_VIEWPORTS == ["desktop", "small"]
    assert not re.search(r"#[0-9a-fA-F]{6}\b",
                         Path("templates/landing.html").read_text())
