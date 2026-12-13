"""Track AH Tropical Aqua palette regressions.

The palette decision (Dec 12, 2026) adapts Tropical Aqua as the
primary accent with button #007e7a and Glacier info, leaving amber
warning and red fail semantics and values unchanged. Colors live
as CSS custom properties in one :root block; every text pair used
must meet WCAG AA, computed here from the token values.
"""

import re
from pathlib import Path

CSS = Path("static/style.css").read_text()


def _tokens():
    root = re.search(r":root \{([^}]*)\}", CSS).group(1)
    return dict(re.findall(r"(--[a-z-]+):\s*(#[0-9a-f]{6});", root))


def _contrast(foreground, background):
    def luminance(hex_color):
        channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        channels = [
            c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    high = max(luminance(foreground), luminance(background))
    low = min(luminance(foreground), luminance(background))
    return (high + 0.05) / (low + 0.05)


# Token authority values from the palette decision.
EXPECTED = {
    "--bg": "#171e28",
    "--surface": "#26303d",
    "--ink": "#e8fffb",
    "--primary": "#00b3a6",
    "--button": "#007e7a",
    "--button-ink": "#ffffff",
    "--info": "#5baff9",
    "--pass": "#8fcf6a",
    # Amber warning and red fail values are unchanged.
    "--warn": "#e8a33d",
    "--fail": "#e5484d",
    "--fail-text": "#ff7b72",
    "--share-fail": "#c2262d",
}


def test_token_values_match_palette_decision():
    tokens = _tokens()
    for name, value in EXPECTED.items():
        assert tokens[name] == value, name


def test_text_pairs_meet_aa():
    tokens = _tokens()
    # Normal text: 4.5:1 on every background it sits on.
    normal = [
        ("--ink", "--bg"), ("--ink", "--surface"),
        ("--ink-soft", "--bg"), ("--ink-soft", "--surface"),
        ("--muted", "--bg"), ("--muted", "--surface"),
        ("--primary", "--bg"), ("--primary", "--surface"),
        ("--info", "--bg"), ("--info", "--surface"),
        ("--pass", "--bg"), ("--pass", "--surface"),
        ("--warn", "--bg"), ("--warn", "--surface"),
        ("--fail-text", "--bg"), ("--fail-text", "--surface"),
        ("--placeholder", "--bg-deep"),
        ("--button-ink", "--button"),
        ("--button-ink", "--button-hover"),
        ("--button-ink", "--button-active"),
        ("--warn-ink", "--warn"),
        ("--muted", "--surface"),
        ("--share-ink", "--share-bg"), ("--share-ink", "--share-surface"),
        ("--share-muted", "--share-bg"), ("--share-muted", "--share-surface"),
        ("--button", "--share-bg"), ("--button", "--share-surface"),
        ("--share-pass", "--share-surface"),
        ("--share-fail", "--share-surface"),
    ]
    for fg, bg in normal:
        ratio = _contrast(tokens[fg], tokens[bg])
        assert ratio >= 4.5, f"{fg} on {bg} is {ratio:.2f}:1"
    # UI components and focus indicators: 3:1.
    ui = [
        ("--primary", "--bg"), ("--primary", "--surface"),
        ("--border", "--bg"), ("--border", "--surface"),
        ("--info", "--surface"),
        ("--border-control", "--bg"), ("--border-control", "--surface"),
    ]
    for fg, bg in ui:
        ratio = _contrast(tokens[fg], tokens[bg])
        assert ratio >= 3.0, f"{fg} on {bg} is {ratio:.2f}:1"


def test_no_hard_coded_colors_outside_tokens():
    body = CSS.split("::selection", 1)[1]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", body)
    assert not re.search(r"rgba?\(", body.replace("rgba(0, 0, 0, 0.25)", ""))
    for template in Path("templates").glob("*.html"):
        text = template.read_text()
        assert not re.search(r"#[0-9a-fA-F]{6}\b", text), template.name
    charts = Path("charts.py").read_text()
    assert not re.search(r"#[0-9a-fA-F]{6}\b", charts)
    assert "var(--primary)" in charts


def test_primary_button_and_states_use_tokens():
    for selector, token in [
        (".btn-primary", "var(--button)"),
        (".btn-primary:hover", "var(--button-hover)"),
        (".btn-primary:active", "var(--button-active)"),
        (".brand", "var(--primary)"),
        (".score-good", "var(--pass)"),
        (".score-warn", "var(--warn)"),
        (".score-bad", "var(--fail-text)"),
    ]:
        rule = re.search(
            r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", CSS
        ).group(1)
        assert token in rule, selector
    assert "::selection" in CSS
    assert "scrollbar-color" in CSS


def test_no_blue_tap_flash_and_keyboard_only_focus_ring():
    # Mouse and touch: no tap highlight, no default outline.
    assert CSS.count("-webkit-tap-highlight-color: transparent") >= 2
    for selector in ["a", "button", "input", "select", "summary"]:
        assert f"{selector}:focus:not(:focus-visible)" in CSS
    # Keyboard: designed ring in brand primary on every tappable.
    ring = re.search(
        r"a:focus-visible,(.*?)outline: 2px solid var\(--primary\);",
        CSS, re.S,
    ).group(1)
    for selector in ["button", "input", "select", "textarea", "summary",
                     ".btn", "a.card", ".tag-chip"]:
        assert f"{selector}:focus-visible" in ring
    assert "outline-offset: 2px" in CSS


def test_reduced_motion_support():
    reduce_block = re.search(
        r"@media \(prefers-reduced-motion: reduce\) \{(.*?)\n\}",
        CSS, re.S,
    ).group(1)
    assert "transition-duration: 0.01ms !important" in reduce_block
    assert "animation-duration: 0.01ms !important" in reduce_block
    assert "scroll-behavior: auto !important" in reduce_block
    # Smooth active states only when motion is welcome.
    assert "@media (prefers-reduced-motion: no-preference)" in CSS
