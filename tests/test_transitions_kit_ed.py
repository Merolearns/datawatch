"""Track ED transitions kit pins.

Skeleton handoff, button-to-progress, origin-aware menu,
hold-to-confirm with keyboard alternative, tab pill glide.
Guards: reduced-motion instant, transform/opacity only,
Escape/return-focus, aria-live progress, no blue tap flash,
focus-visible unchanged, velocity tilt nowhere.
"""

import re
from pathlib import Path

CSS = Path("static/style.css").read_text()
JS = Path("static/app.js").read_text()
TEMPLATES = {p.name: p.read_text()
             for p in Path("templates").glob("*.html")}


def test_skeleton_handoff_dashboard_and_dataset():
    for name in ("dashboard.html", "dataset.html"):
        assert "data-skeleton" in TEMPLATES[name], name
        assert "skeleton-bar" in TEMPLATES[name], name
    assert ".skeleton.is-active" in CSS
    assert "aria-busy" in JS
    assert "showSkeleton" in JS
    assert "pageshow" in JS


def test_button_to_progress_live_and_no_shift():
    assert "btn-progress-bar" in CSS
    assert "btn-progress-glide" in CSS
    assert "data-progress-live" in TEMPLATES["base.html"]
    assert 'aria-live="polite"' in TEMPLATES["base.html"]
    assert "Working, please wait." in JS
    assert "minWidth" in JS  # width reserved, no layout shift


def test_origin_aware_menu_escape_return_focus():
    dataset = TEMPLATES["dataset.html"]
    assert "data-menu-button" in dataset
    assert 'aria-haspopup="menu"' in dataset
    assert 'aria-expanded="false"' in dataset
    assert 'role="menu"' in dataset
    assert "transformOrigin" in JS
    assert '"Escape"' in JS
    assert "close(true)" in JS  # return focus to button
    assert "ArrowDown" in JS and "ArrowUp" in JS
    # Closed menu items leave the tab order.
    assert "visibility: hidden" in CSS


def test_hold_to_confirm_destructive_with_alternative():
    for name in ("dataset_delete.html", "account.html"):
        text = TEMPLATES[name]
        assert "data-hold-confirm" in text, name
        assert "data-hold-alternative" in text, name
        assert 'type="submit"' in text, name
    assert "HOLD_MS" in JS
    assert "pointerdown" in JS and "pointerup" in JS
    assert "requestSubmit" in JS
    # Hold is destructive only: no hold on ordinary pages.
    for name, text in TEMPLATES.items():
        if name not in ("dataset_delete.html", "account.html"):
            assert "data-hold-confirm" not in text, name


def test_tab_pill_glide_transform_only():
    dataset = TEMPLATES["dataset.html"]
    assert "data-tab-pill" in dataset
    assert "data-tab-pill-indicator" in dataset
    assert ".tab-pill" in CSS
    assert "translate(" in JS
    assert "aria-current" in JS


def test_guards_reduced_motion_tap_flash_no_tilt():
    assert "prefers-reduced-motion: reduce" in CSS
    assert "prefers-reduced-motion: no-preference" in CSS
    assert "-webkit-tap-highlight-color: transparent" in CSS
    assert ":focus-visible" in CSS
    lowered = (CSS + JS).lower()
    assert "tilt" not in lowered.replace(
        "velocity tilt", "").replace("tilt is rejected", "")
    # New transitions animate transform/opacity only.
    for match in re.finditer(r"transition: ([^;]+);", CSS):
        props = match.group(1)
        if any(name in props for name in
               ("menu-panel", "tab-pill")):
            assert "width" not in props
            assert "height" not in props
    kit = CSS[CSS.index("Transitions kit"):]
    kit = kit[:kit.index("@media (forced-colors")]
    for prop in ("transition: width", "transition: height",
                 "transition: top", "transition: left",
                 "transition: margin", "transition: padding"):
        assert prop not in kit, prop
