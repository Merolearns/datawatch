"""Track AK rendered accessibility inventory proof.

Track AJ asserted forced-colors and print behavior by string
matching. This suite inventories the whole stylesheet and the
templates instead, so a new colored component or interactive
element fails here until it gains forced-colors coverage, print
coverage, and a focus ring:

- Every base declaration that paints (color, background, border,
  outline, shadow, fill, stroke, and friends) must resolve
  through tokens remapped in forced-colors and in print, be
  overridden in that mode, or sit on an allowlist with a reason.
- Token remaps must be semantically right: a token used as text
  color remaps to a text color, a token used as background
  remaps to a surface color. This catches specificity traps like
  share links taking the button token, which is white on paper.
- Every interactive element in the templates has a print
  disposition (hidden, styled, or allowlisted with a reason).
- Tab order: skip link first, no tabindex, no CSS reordering,
  and every interactive element matches a focus-visible rule in
  the base sheet and in forced-colors.
- Print margin boxes carry report identity and page numbers
  inside the page margin, clear of the content.
"""

import re
from pathlib import Path

CSS = Path("static/style.css").read_text()
TEMPLATES = {p.name: p.read_text() for p in Path("templates").glob("*.html")}

COLOR_PROPS = {
    "color", "background", "background-color", "background-image",
    "border", "border-top", "border-right", "border-bottom",
    "border-left", "border-color", "border-top-color",
    "border-right-color", "border-bottom-color",
    "border-left-color", "outline", "outline-color", "box-shadow",
    "text-shadow", "fill", "stroke", "caret-color", "accent-color",
    "scrollbar-color", "text-decoration-color", "column-rule",
    "column-rule-color", "-webkit-tap-highlight-color",
}

# A mode declaration of the key property also covers the values.
PROP_COVERS = {
    "border": {"border", "border-color", "border-top",
               "border-right", "border-bottom", "border-left",
               "border-top-color", "border-right-color",
               "border-bottom-color", "border-left-color"},
    "background": {"background", "background-color",
                   "background-image"},
    "outline": {"outline", "outline-color"},
}

NEUTRAL = {"transparent", "none", "inherit", "currentcolor",
           "initial", "unset", "auto"}
SYSTEM_TEXT = {"canvastext", "buttontext", "fieldtext", "linktext",
               "highlighttext", "graytext", "visitedtext",
               "activetext"}
SYSTEM_SURFACE = {"canvas", "buttonface", "field", "highlight"}
# Print remap values are CSS color keywords; luminance decides
# whether a remap can carry text or sit behind it.
KEYWORD_LUMINANCE = {
    "white": 1.0, "black": 0.0, "dimgray": 0.13, "gray": 0.22,
    "darkgreen": 0.045, "saddlebrown": 0.06, "darkred": 0.025,
}

# (selector, property) -> reason. Every entry must stay in use;
# the test fails on stale allowlist rows so reasons cannot rot.
FORCED_ALLOWLIST = {}
PRINT_ALLOWLIST = {}
# (tag, class) -> reason for interactive elements with no print
# disposition rule.
PRINT_INTERACTIVE_ALLOWLIST = {}


def _parse_css(css):
    """Return (rules, page) where rules are dicts with media
    context tuple, selector list, and declarations; page holds
    @page declarations and margin boxes."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules = []
    page = {"decls": {}, "boxes": {}}

    def declarations(body):
        decls = {}
        for chunk in body.split(";"):
            if ":" in chunk:
                prop, value = chunk.split(":", 1)
                decls[prop.strip()] = value.strip()
        return decls

    def walk(text, media):
        i = 0
        while i < len(text):
            brace = text.find("{", i)
            if brace == -1:
                return
            prelude = text[i:brace].strip()
            depth = 0
            j = brace
            while j < len(text):
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            body = text[brace + 1:j]
            if prelude.startswith("@media"):
                walk(body, media + (prelude,))
            elif prelude.startswith("@page"):
                for box in re.finditer(r"@([\w-]+)\s*\{([^}]*)\}", body):
                    page["boxes"][box.group(1)] = declarations(
                        box.group(2))
                page["decls"] = declarations(
                    re.sub(r"@[\w-]+\s*\{[^}]*\}", "", body))
            elif prelude.startswith("@"):
                pass  # keyframes and friends paint nothing here
            elif prelude:
                selectors = [s.strip() for s in
                             re.split(r",(?![^\[]*\])", prelude)
                             if s.strip()]
                rules.append({"media": media, "selectors": selectors,
                              "decls": declarations(body)})
            i = j + 1

    walk(css, ())
    return rules, page


RULES, PAGE = _parse_css(CSS)
BASE_RULES = [r for r in RULES
              if not any("forced-colors" in m or m == "@media print"
                         for m in r["media"])]
FORCED_RULES = [r for r in RULES
                if any("forced-colors" in m for m in r["media"])]
PRINT_RULES = [r for r in RULES if "@media print" in r["media"]]


def _tokens(rules):
    for rule in rules:
        if rule["selectors"] == [":root"]:
            return {k: v for k, v in rule["decls"].items()
                    if k.startswith("--")}
    return {}


BASE_TOKENS = _tokens(BASE_RULES)
FORCED_TOKENS = _tokens(FORCED_RULES)
PRINT_TOKENS = _tokens(PRINT_RULES)


def _mode_props(rules):
    """Selector -> properties declared for it in a mode block."""
    props = {}
    for rule in rules:
        if rule["selectors"] == [":root"]:
            continue
        for selector in rule["selectors"]:
            props.setdefault(selector, set()).update(rule["decls"])
    return props


def _color_atoms(value):
    """Classify the colors in a declaration value."""
    atoms = []
    for token in re.findall(r"var\((--[\w-]+)\)", value):
        atoms.append(("token", token))
    rest = re.sub(r"var\(--[\w-]+\)", "", value)
    if re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", rest):
        atoms.append(("hardcoded", rest.strip()))
    for word in re.findall(r"[a-zA-Z][\w-]*", rest):
        lowered = word.lower()
        if lowered in NEUTRAL or lowered in (
                "solid", "dashed", "dotted", "double", "inset",
                "outset", "groove", "ridge", "hidden", "thin",
                "medium", "thick", "px", "rem", "em", "pt"):
            continue
        if lowered in SYSTEM_TEXT or lowered in SYSTEM_SURFACE:
            atoms.append(("system", lowered))
        elif lowered in KEYWORD_LUMINANCE:
            atoms.append(("keyword", lowered))
    return atoms


def _uncovered(mode_rules, mode_tokens, allowlist):
    mode_props = _mode_props(mode_rules)
    problems = []
    used_allowlist = set()
    for rule in BASE_RULES:
        for prop, value in rule["decls"].items():
            if prop not in COLOR_PROPS:
                continue
            atoms = _color_atoms(value)
            if not atoms:
                continue
            for selector in rule["selectors"]:
                if (selector, prop) in allowlist:
                    used_allowlist.add((selector, prop))
                    continue
                overridden = any(
                    prop in PROP_COVERS.get(declared, {declared})
                    for declared in mode_props.get(selector, set()))
                if overridden:
                    continue
                bad = [a for a in atoms
                       if a[0] == "hardcoded"
                       or (a[0] == "token" and a[1] not in mode_tokens)
                       or a[0] in ("system", "keyword")]
                if bad:
                    problems.append(
                        f"{selector} {{ {prop}: {value} }} -> {bad}")
    stale = set(allowlist) - used_allowlist
    return problems, stale


def test_every_token_remapped_in_both_modes():
    assert set(FORCED_TOKENS) == set(BASE_TOKENS), (
        set(BASE_TOKENS) ^ set(FORCED_TOKENS))
    assert set(PRINT_TOKENS) == set(BASE_TOKENS), (
        set(BASE_TOKENS) ^ set(PRINT_TOKENS))


def test_forced_colors_inventory_covers_every_paint():
    problems, stale = _uncovered(FORCED_RULES, FORCED_TOKENS,
                                 FORCED_ALLOWLIST)
    assert not problems, "\n".join(problems)
    assert not stale, f"stale allowlist: {stale}"


def test_print_inventory_covers_every_paint():
    problems, stale = _uncovered(PRINT_RULES, PRINT_TOKENS,
                                 PRINT_ALLOWLIST)
    assert not problems, "\n".join(problems)
    assert not stale, f"stale allowlist: {stale}"


def _semantic_problems(mode_rules, mode_tokens, mode):
    """A token used as text color must remap to a text color and
    a token used as background to a surface color, unless the
    selector is overridden in the mode. Catches white-on-white
    specificity traps token remapping alone cannot see."""
    mode_props = _mode_props(mode_rules)
    problems = []
    for rule in BASE_RULES:
        for prop in ("color", "background", "background-color"):
            value = rule["decls"].get(prop)
            if not value:
                continue
            match = re.fullmatch(r"var\((--[\w-]+)\)", value)
            if not match:
                continue
            token = match.group(1)
            remap = mode_tokens.get(token, "").lower()
            if mode == "forced":
                ok = remap in (SYSTEM_TEXT if prop == "color"
                               else SYSTEM_SURFACE)
            else:
                luminance = KEYWORD_LUMINANCE.get(remap)
                ok = luminance is not None and (
                    luminance < 0.35 if prop == "color"
                    else luminance > 0.5)
            if ok:
                continue
            for selector in rule["selectors"]:
                if prop not in mode_props.get(selector, set()):
                    problems.append(
                        f"{selector} {{ {prop}: var({token}) }} "
                        f"remaps to {remap or 'nothing'} in {mode}")
    return problems


def test_token_remaps_are_semantically_text_or_surface():
    assert not _semantic_problems(FORCED_RULES, FORCED_TOKENS,
                                  "forced")
    assert not _semantic_problems(PRINT_RULES, PRINT_TOKENS, "print")


def test_print_text_tokens_meet_aa_on_paper():
    """Pair check behind the luminance tripwire: every token
    used as a text color prints at AA contrast on white, unless
    the selector is overridden in print."""
    keyword_hex = {"white": "#ffffff", "black": "#000000",
                   "dimgray": "#696969", "gray": "#808080",
                   "darkgreen": "#006400", "saddlebrown": "#8b4513",
                   "darkred": "#8b0000"}

    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255
                    for i in (1, 3, 5)]
        channels = [c / 12.92 if c <= 0.03928
                    else ((c + 0.055) / 1.055) ** 2.4
                    for c in channels]
        return (0.2126 * channels[0] + 0.7152 * channels[1]
                + 0.0722 * channels[2])

    mode_props = _mode_props(PRINT_RULES)
    problems = []
    for rule in BASE_RULES:
        value = rule["decls"].get("color", "")
        match = re.fullmatch(r"var\((--[\w-]+)\)", value)
        if not match:
            continue
        remap = PRINT_TOKENS.get(match.group(1), "").lower()
        hex_value = keyword_hex.get(remap)
        if hex_value is None:
            continue
        ratio = 1.05 / (luminance(hex_value) + 0.05)
        if ratio >= 4.5:
            continue
        for selector in rule["selectors"]:
            if "color" not in mode_props.get(selector, set()):
                problems.append(
                    f"{selector} prints {remap} at {ratio:.2f}:1")
    assert not problems, "\n".join(problems)


def test_chart_paint_tokens_remapped_and_svg_overridden():
    charts = Path("charts.py").read_text()
    painted = set(re.findall(r'(?:fill|stroke)="(var\(--[\w-]+\)|[^"]+)"',
                             charts))
    assert painted, "chart paint inventory is empty"
    for value in painted:
        if value == "none":
            continue
        token = re.fullmatch(r"var\((--[\w-]+)\)", value)
        assert token, f"hard-coded chart paint: {value}"
        assert token.group(1) in FORCED_TOKENS
        assert token.group(1) in PRINT_TOKENS
    for mode_rules in (FORCED_RULES, PRINT_RULES):
        selectors = {s for r in mode_rules for s in r["selectors"]}
        for element in ("polyline", "circle", "line", "text"):
            assert f"svg {element}" in selectors, element


def test_no_inline_styles_bypass_the_inventory():
    for name, text in TEMPLATES.items():
        assert 'style="' not in text, name


# --- Interactive inventory: print disposition and tab order ---

INTERACTIVE = re.compile(
    r"<(a|button|input|select|textarea|summary)\b([^>]*)>", re.I)


def _interactive_elements(text):
    text = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "", text, flags=re.S)
    elements = []
    for tag, attrs in INTERACTIVE.findall(text):
        tag = tag.lower()
        classes = []
        class_match = re.search(r'class="([^"]*)"', attrs)
        if class_match:
            classes = class_match.group(1).split()
        type_match = re.search(r'type="([^"]*)"', attrs)
        input_type = type_match.group(1) if type_match else None
        if tag == "a" and "href" not in attrs:
            continue
        if tag == "input" and input_type == "hidden":
            continue
        elements.append({"tag": tag, "classes": classes,
                         "type": input_type, "attrs": attrs})
    return elements


def _selector_matches(selector, element):
    """Match the simple selectors this stylesheet uses against an
    element: tag, .class, tag.class, [type=x], descendants by
    their last compound, and pseudo-classes ignored."""
    compound = selector.split()[-1]
    compound = re.sub(r"::?[\w-]+(\([^)]*\))?", "", compound)
    if compound in ("", "*"):
        return True
    type_match = re.search(r'\[type="([^"]*)"\]', compound)
    if type_match and element["type"] != type_match.group(1):
        return False
    compound = re.sub(r"\[[^\]]*\]", "", compound)
    parts = compound.split(".")
    tag = parts[0]
    if tag and tag != element["tag"]:
        return False
    return all(cls in element["classes"] for cls in parts[1:] if cls)


def test_every_interactive_element_has_print_disposition():
    hidden, styled = [], []
    for rule in PRINT_RULES:
        target = (hidden if rule["decls"].get("display") == "none"
                  else styled)
        target.extend(rule["selectors"])
    problems = []
    used_allowlist = set()
    seen = set()
    for name, text in TEMPLATES.items():
        for element in _interactive_elements(text):
            key = (element["tag"], tuple(element["classes"]),
                   element["type"])
            if key in seen:
                continue
            seen.add(key)
            if any(_selector_matches(s, element) for s in hidden):
                continue
            if any(_selector_matches(s, element) for s in styled):
                continue
            allow_key = (element["tag"],
                         element["classes"][0]
                         if element["classes"] else "")
            if allow_key in PRINT_INTERACTIVE_ALLOWLIST:
                used_allowlist.add(allow_key)
                continue
            problems.append(f"{name}: <{element['tag']} "
                            f"class={' '.join(element['classes'])} "
                            f"type={element['type']}>")
    assert not problems, "\n".join(problems)
    assert not (set(PRINT_INTERACTIVE_ALLOWLIST) - used_allowlist)


def _focus_visible_selectors(rules):
    selectors = []
    for rule in rules:
        outline = rule["decls"].get("outline", "")
        if outline and "none" not in outline:
            selectors.extend(s for s in rule["selectors"]
                             if ":focus-visible" in s)
    return selectors


TAB_TEMPLATES = ("landing.html", "check.html", "dataset_new.html",
                 "dataset.html", "run.html", "share.html",
                 "base.html")


def test_tab_order_inventory_and_focus_rings():
    # Nothing reorders tab sequence visually or by attribute.
    # The one allowed tabindex is -1 on the skip-link target, so
    # activating the skip link moves keyboard focus, not just
    # the scroll position.
    for name in TAB_TEMPLATES:
        for value in re.findall(r'tabindex="(-?\d+)"',
                                TEMPLATES[name]):
            assert value == "-1", (name, value)
        stripped = TEMPLATES[name].replace('tabindex="-1"', "")
        assert "tabindex" not in stripped, name
    for rule in RULES:
        assert "order" not in rule["decls"], rule["selectors"]
        assert rule["decls"].get("flex-direction") not in (
            "row-reverse", "column-reverse")
        assert rule["decls"].get("direction") != "rtl"
    base_focus = _focus_visible_selectors(BASE_RULES)
    forced_focus = _focus_visible_selectors(FORCED_RULES)
    assert base_focus and forced_focus
    problems = []
    seen = set()
    for name in TAB_TEMPLATES:
        for element in _interactive_elements(TEMPLATES[name]):
            key = (element["tag"], tuple(element["classes"]))
            if key in seen:
                continue
            seen.add(key)
            for label, selectors in (("base", base_focus),
                                     ("forced", forced_focus)):
                if not any(_selector_matches(s, element)
                           for s in selectors):
                    problems.append(
                        f"{name}: <{element['tag']} "
                        f"class={' '.join(element['classes'])}> "
                        f"has no {label} focus-visible rule")
    assert not problems, "\n".join(problems)


def test_skip_link_first_and_targets_main():
    for name in ("base.html", "share.html"):
        text = TEMPLATES[name]
        elements = _interactive_elements(text)
        assert elements, name
        first = elements[0]
        assert first["tag"] == "a"
        assert "skip-link" in first["classes"], name
        assert 'href="#main"' in text, name
        assert 'id="main"' in text, name


def test_micro_interactions_polish_layer():
    """Owner order Dec 13: hover lift and glow, pressed scale,
    input focus ring, brand checkbox/radio, busy feedback.
    Mouse, touch, and keyboard states each covered; animation
    gated by reduced-motion with bounded durations."""
    def rules_with(media_part, selector_part):
        return [r for r in RULES
                if any(media_part in m for m in r["media"])
                and any(selector_part in s for s in r["selectors"])]

    # Hover lift is pointer-only so touch never sticks.
    hover = rules_with("hover: hover", ".btn-primary:hover")
    assert hover and "translateY(-1px)" in hover[0]["decls"]["transform"]
    assert "color-mix" in hover[0]["decls"]["box-shadow"]
    assert "var(--primary)" in hover[0]["decls"]["box-shadow"]
    assert rules_with("hover: hover", "a.card:hover")
    assert rules_with("hover: hover", "summary:hover")
    # Pressed state for mouse and touch.
    active = [r for r in BASE_RULES
              if ".btn:active" in r["selectors"]]
    assert active and "scale(0.98)" in active[0]["decls"]["transform"]
    # Input focus ring for mouse and keyboard alike.
    focus = [r for r in BASE_RULES
             if "input:focus" in r["selectors"]]
    assert focus
    assert focus[0]["decls"]["border-color"] == "var(--primary)"
    assert "color-mix" in focus[0]["decls"]["box-shadow"]
    # Brand checkbox and radio.
    accent = [r for r in BASE_RULES
              if 'input[type="checkbox"]' in r["selectors"]
              and "accent-color" in r["decls"]]
    assert accent
    assert accent[0]["decls"]["accent-color"] == "var(--button)"
    # Busy feedback style plus the scripts that set it.
    busy = [r for r in BASE_RULES
            if any("aria-busy" in s for s in r["selectors"])]
    assert busy and busy[0]["decls"]["cursor"] == "progress"
    app_js = Path("static/app.js").read_text()
    assert 'setAttribute("aria-busy", "true")' in app_js
    # Print date is server-rendered now, no script fills it.
    assert "print-date" not in app_js
    assert '"Downloaded"' in TEMPLATES["check_result.html"]
    # Every transition lives in the no-preference gate (or the
    # reduce override) and durations stay at or under 300ms.
    for rule in RULES:
        for prop in ("transition", "transition-duration"):
            if prop not in rule["decls"]:
                continue
            media = " ".join(rule["media"])
            assert "prefers-reduced-motion" in media, (
                rule["selectors"], rule["decls"][prop])
            if "no-preference" in media:
                for ms in re.findall(r"(\d+)ms",
                                     rule["decls"][prop]):
                    assert int(ms) <= 300, rule["decls"][prop]
    # Forced-colors and print strip the glow and lift.
    forced = _mode_props(FORCED_RULES)
    assert "box-shadow" in forced[".btn-primary"]
    assert "transform" in forced[".btn-primary"]
    assert "accent-color" in forced['input[type="checkbox"]']
    printed = _mode_props(PRINT_RULES)
    assert "box-shadow" in printed["input"]


def test_print_margin_boxes_carry_report_identity():
    boxes = PAGE["boxes"]
    for box in ("top-left", "top-right", "bottom-left",
                "bottom-center", "bottom-right"):
        assert box in boxes, box
    assert "string(doctitle)" in boxes["top-left"]["content"]
    assert boxes["top-left"]["text-overflow"] == "ellipsis"
    assert boxes["top-left"]["white-space"] == "nowrap"
    assert "DataWatch" in boxes["top-right"]["content"]
    assert "DataWatch" in boxes["bottom-left"]["content"]
    assert "string(printdate)" in boxes["bottom-center"]["content"]
    assert "counter(page)" in boxes["bottom-right"]["content"]
    assert "counter(pages)" in boxes["bottom-right"]["content"]
    # Rules above the footer and below the header.
    assert "border-bottom" in boxes["top-left"]
    assert "border-top" in boxes["bottom-left"]
    # Margin boxes sit inside the page margin, clear of content:
    # margin at least 1.2cm, box text at most 10pt.
    margin = PAGE["decls"]["margin"]
    assert float(re.match(r"([\d.]+)cm", margin).group(1)) >= 1.2
    for box in boxes.values():
        size = float(re.match(r"([\d.]+)pt",
                              box["font-size"]).group(1))
        assert size <= 10
    # Title and date strings are set from real page content.
    print_css = "\n".join(
        f"{s} {{ {'; '.join(f'{k}: {v}' for k, v in r['decls'].items())} }}"
        for r in PRINT_RULES for s in r["selectors"])
    assert "string-set: doctitle content()" in print_css
    assert "string-set: printdate content()" in print_css
    for name in ("base.html", "share.html"):
        text = TEMPLATES[name]
        assert 'class="print-date sr-only"' in text, name
        assert "{{ print_date }}" in text, name
        assert 'aria-hidden="true"' in text, name
        # External script, no per-response nonce in the body:
        # identical requests stay byte-identical.
        assert "static_url('app.js')" in text, name
        assert "csp_nonce" not in text, name
