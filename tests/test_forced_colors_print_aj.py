"""Track AJ forced-colors, print, and decorative border regressions.

Forced-colors mode maps tokens to system colors with visible
borders and a CanvasText focus ring; status is carried by text
labels already in the templates. Print remaps tokens to paper
values, hides nav and controls, and keeps tables whole. The
decorative border clears 3:1 on surface and background.
"""

import re
from pathlib import Path

CSS = Path("static/style.css").read_text()


def _block(media):
    start = CSS.index(media)
    depth = 0
    for i in range(CSS.index("{", start), len(CSS)):
        if CSS[i] == "{":
            depth += 1
        elif CSS[i] == "}":
            depth -= 1
            if depth == 0:
                return CSS[start:i + 1]
    raise AssertionError(media)


def _contrast(foreground, background):
    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        channels = [
            c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    high = max(luminance(foreground), luminance(background))
    low = min(luminance(foreground), luminance(background))
    return (high + 0.05) / (low + 0.05)


def test_decorative_border_clears_3_to_1():
    root = re.search(r":root \{([^}]*)\}", CSS).group(1)
    tokens = dict(re.findall(r"(--[a-z-]+):\s*(#[0-9a-f]{6});", root))
    for bg in ("--surface", "--bg", "--bg-deep"):
        ratio = _contrast(tokens["--border"], tokens[bg])
        assert ratio >= 3.0, f"--border on {bg} is {ratio:.2f}:1"
    # Palette decision values untouched by the border raise.
    assert tokens["--primary"] == "#00b3a6"
    assert tokens["--button"] == "#007e7a"
    assert tokens["--info"] == "#5baff9"
    assert tokens["--warn"] == "#e8a33d"
    assert tokens["--fail"] == "#e5484d"


def test_forced_colors_maps_tokens_to_system_colors():
    block = _block("@media (forced-colors: active)")
    for token, system in [
        ("--bg", "Canvas"), ("--surface", "Canvas"),
        ("--ink", "CanvasText"), ("--muted", "CanvasText"),
        ("--border", "CanvasText"), ("--border-control", "ButtonBorder"),
        ("--primary", "LinkText"), ("--button", "ButtonFace"),
        ("--button-ink", "ButtonText"), ("--placeholder", "GrayText"),
        ("--share-bg", "Canvas"), ("--share-ink", "CanvasText"),
    ]:
        assert f"{token}: {system};" in block, token
    # Status hues collapse to text color; labels carry the meaning.
    for token in ("--pass", "--warn", "--fail-text",
                  "--share-pass", "--share-fail"):
        assert f"{token}: CanvasText;" in block, token


def test_forced_colors_borders_focus_and_chart():
    block = _block("@media (forced-colors: active)")
    # Cards and controls keep visible borders.
    assert "border: 1px solid CanvasText;" in block
    assert "border: 1px solid ButtonBorder;" in block
    assert "background: Field;" in block
    assert "color: FieldText;" in block
    assert "color: GrayText;" in block
    assert "box-shadow: none;" in block
    # Primary action reads as the selected system element; the
    # static badge stays a plain button face so Highlight keeps
    # meaning selected, and selection stays visible on it.
    assert "background: Highlight;" in block
    assert "color: HighlightText;" in block
    badge = re.search(r"\.badge \{([^}]*)\}", block).group(1)
    assert "background: ButtonFace;" in badge
    assert "color: ButtonText;" in badge
    # Focus ring in CanvasText on the same tappables as the base
    # ring: a Highlight outline would vanish on the Highlight
    # primary button.
    ring = re.search(r"a:focus-visible,(.*?)outline: 2px solid CanvasText;",
                     block, re.S).group(1)
    for selector in ("button", "input", "select", "textarea",
                     "summary", ".btn", "a.card", ".tag-chip"):
        assert f"{selector}:focus-visible" in ring
    # Links underlined, not hue-only.
    assert "color: LinkText;" in block
    assert "text-decoration: underline;" in block
    # Chart paint follows the system palette, labels stay text.
    assert "svg polyline" in block and "stroke: Highlight;" in block
    assert "svg circle" in block and "fill: Highlight;" in block
    assert "svg text" in block and "fill: CanvasText;" in block


def test_status_is_text_not_hue_alone():
    share = Path("templates/share.html").read_text()
    for label in ("Failed", "Passed with warnings", "Passed"):
        assert label in share
    dashboard = Path("templates/dashboard.html").read_text()
    for label in ("Late", "Failing", "Healthy"):
        assert label in dashboard


def test_chart_has_text_labels_and_title():
    from charts import score_trend_svg

    svg = score_trend_svg([
        {"created_at": "2026-12-01T00:00:00", "score": 87.5},
        {"created_at": "2026-12-08T00:00:00", "score": 100.0},
    ])
    assert "<title>Score trend chart, latest score 100.0, range 87.5 to 100.0</title>" in svg
    assert 'role="img"' in svg
    assert ">87.5</text>" in svg
    assert ">2026-12-01</text>" in svg


def test_print_remaps_tokens_to_paper():
    block = _block("@media print")
    for token, value in [
        ("--bg", "white"), ("--surface", "white"),
        ("--ink", "black"), ("--muted", "dimgray"),
        ("--border", "gray"), ("--pass", "darkgreen"),
        ("--warn", "saddlebrown"), ("--fail-text", "darkred"),
    ]:
        assert f"{token}: {value};" in block, token
    # Paper pairs meet AA for text, 3:1 for borders.
    keywords = {"white": "#ffffff", "black": "#000000",
                "dimgray": "#696969", "gray": "#808080",
                "darkgreen": "#006400", "saddlebrown": "#8b4513",
                "darkred": "#8b0000"}
    for fg in ("black", "dimgray", "darkgreen", "saddlebrown", "darkred"):
        assert _contrast(keywords[fg], keywords["white"]) >= 4.5, fg
    assert _contrast(keywords["gray"], keywords["white"]) >= 3.0


def test_print_hides_controls_and_keeps_tables_whole():
    block = _block("@media print")
    hidden = re.search(r"([^{}]+)\{\s*display: none;", block).group(1)
    for selector in (".topbar", ".foot", ".skip-link", ".btn", "button",
                     'input[type="file"]', ".share-downloads"):
        assert selector in hidden, selector
    # Form controls carry state the printed numbers depend on, so
    # they are not hidden; their values print as plain text.
    for selector in ("input,", "select,", "textarea,", ".inline-form"):
        assert selector not in hidden, selector
    assert "border: 1px solid gray;" in block
    assert "details > *" in block
    assert "print-color-adjust: exact;" in block
    assert "@page" in block
    assert "max-width: none;" in block
    assert "display: table;" in block
    assert "overflow: visible;" in block
    assert "display: table-header-group;" in block
    assert "break-inside: avoid;" in block
    assert "break-after: avoid;" in block
    # Share link URLs print beside the link text.
    assert 'content: " (" attr(href) ")";' in block
    assert ".share-panel a[href]::after" in block
    # Chart prints in black and gray with its labels.
    assert "svg polyline" in block and "stroke: black;" in block
    assert "svg text" in block and "fill: black;" in block
