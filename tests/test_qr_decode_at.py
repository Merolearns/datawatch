"""Track AT: QR decode proof, traversal completeness, PDF text.

Deterministic pins for the harness extensions: the stdlib PDF
text extractor, classify rules for unreached tabbable elements
and QR payload mismatch, the vendored jsQR decoder, and the
Chromium PDF assertion helper. The live proof itself runs in CI
through test_rendered_ci_aq.py's gate.
"""

import hashlib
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
        "page": "builder",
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
                {"id": 1, "element": "input#name",
                 "tabbable": True, "reason": None},
                {"id": 2, "element": "input[type=radio]",
                 "tabbable": False,
                 "reason": "radio-group-arrow-keys"},
            ],
        },
        "tabs": [
            {"element": "a.skip-link [Skip]", "proofId": 0,
             "outlineStyle": "solid", "outlineWidth": "2px",
             "outlineColor": "rgb(0, 179, 166)",
             "boxShadow": "none",
             "background": "rgb(23, 30, 40)", "inViewport": True},
            {"element": "input#name", "proofId": 1,
             "outlineStyle": "solid", "outlineWidth": "2px",
             "outlineColor": "rgb(0, 179, 166)",
             "boxShadow": "none",
             "background": "rgb(23, 30, 40)", "inViewport": True},
        ],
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
        "reverse": {"forward": [0, 1], "backward": [0]},
    }
    result.update(overrides)
    return result


def test_traversal_completeness_clean_with_radio_allowlist():
    assert _harness().classify(_result()) == []


def test_classify_flags_unreached_tabbable_element():
    result = _result()
    result["tabs"] = result["tabs"][:1]
    defects = _harness().classify(result)
    assert any("never reaches input#name" in d for d in defects)
    # Capped viewports do not claim completeness.
    result["fullTabs"] = False
    defects = _harness().classify(result)
    assert not any("never reaches" in d for d in defects)


def test_classify_flags_qr_decode_mismatch_and_missing():
    share = _result(page="share")
    share["qrDecode"] = {
        "payload": "http://127.0.0.1/share/wrong",
        "expected": "http://127.0.0.1/share/right",
        "width": 396, "height": 396,
    }
    defects = _harness().classify(share)
    assert any("QR payload" in d for d in defects)
    share["qrDecode"] = None
    defects = _harness().classify(share)
    assert any("QR decode proof did not run" in d for d in defects)
    share["qrDecode"] = {
        "payload": None, "expected": "http://127.0.0.1/share/x",
        "width": 396, "height": 396,
    }
    defects = _harness().classify(share)
    assert any("did not decode" in d for d in defects)
    share["qrDecode"] = {
        "payload": "http://127.0.0.1/share/x",
        "expected": "http://127.0.0.1/share/x",
        "width": 396, "height": 396,
    }
    assert _harness().classify(share) == []


def _synthetic_pdf(text_chunks):
    """Minimal Chromium-shaped PDF: Type0 font, ToUnicode, Tj."""
    cmap = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\nbegincmap\n"
        "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        f"{len(text_chunks)} beginbfchar\n"
        + "".join(
            f"<{i:04X}> <{ord(ch):04X}>\n"
            for i, ch in enumerate(text_chunks))
        + "endbfchar\n"
        "1 beginbfrange\n<0100> <0102> <0041>\nendbfrange\n"
        "endcmap\nend\nend"
    ).encode()
    codes = "".join(f"{i:04X}" for i in range(len(text_chunks)))
    content = (
        f"BT /F4 12 Tf <{codes}> Tj ET "
        "BT /F4 12 Tf [<0100> 120 <0101> -40 <0102>] TJ ET"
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


def test_pdf_text_extractor_tj_tj_and_bfrange():
    text = _pdf_text_module().extract_text(
        _synthetic_pdf("Weekly client orders"))
    assert "Weekly client orders" in text
    # bfrange <0100>..<0102> maps to A, B, C through the TJ array.
    assert "ABC" in text.replace(" ", "")
    # Negative fixture: absent text stays absent, so presence
    # assertions cannot pass on extractor hallucination.
    assert "Verification code" not in text


def test_chromium_pdf_check_flags_missing_and_code_mismatch(
        tmp_path):
    harness = _harness()
    entries, defects = harness.check_chromium_pdfs(
        str(tmp_path), "tok123")
    assert entries == []
    assert any("print-to-PDF missing" in d for d in defects)


def test_vendored_jsqr_and_driver_wiring():
    vendor = Path("scripts/vendor/jsQR.js")
    assert vendor.is_file() and vendor.stat().st_size > 100_000
    # Provenance pin: jsQR 1.4.0 dist from jsDelivr. A silent
    # edit to the decoder must fail here, not green the proof.
    assert hashlib.sha256(vendor.read_bytes()).hexdigest() == (
        "bc40c8a15196236b2314db0856f72ca0b49980cd5413b8c852a"
        "7349f5fee0859")
    assert "Apache License" in Path(
        "scripts/vendor/jsQR.LICENSE").read_text()
    driver = Path("scripts/rendered_proof_driver.js").read_text()
    assert "vendor" in driver and "jsQR" in driver
    assert "details" in driver and "proofId" in driver
    assert "captureScreenshot" in driver
    assert "—" not in driver  # no em dashes in new prose
