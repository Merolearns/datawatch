"""Rendered accessibility proof for DataWatch (AP-BC).

Boots a scratch instance on loopback with a seeded database, drives
a headless Chromium shell over the DevTools protocol (Node driver in
rendered_proof_driver.js), and audits the main pages at desktop and
375px widths: horizontal overflow, tap-target sizes, real Tab-key
traversal with focus-indicator checks, forced-colors emulation,
reduced-motion emulation, print-media emulation, and Chromium
print-to-PDF. Track AT adds traversal completeness (details
expanded, every tabbable element reached or allowlisted with a
reason), QR decode from a screenshot of the printed code, and
Chromium PDF text assertions through scripts/pdf_text.py. Track
AV exercises radio arrow keys for real, fails on inventory
blind spots (shadow DOM, iframes, canvas, ARIA-role widgets,
post-load script injection) unless allowlisted with a reason,
and asserts identity text is positioned inside the PDF page
box in both engines. Track AW completes the core loop
keyboard-only (sign in, template dataset, add-row column, save,
file-picker upload, run result, share create and revoke, focus
asserted after every step) and asserts accessibility-tree roles
and names for primary controls on the core pages. Track AZ
walks the failure paths keyboard-only (wrong password,
builder validation error with summary link to the field,
failed check acknowledged, session expiry with draft
restore), asserts Shift+Tab reverse traversal on builder
and run, and bounds tab-stop counts per page. Track BC
proves true server-side session invalidation (password
changed in a second session, cookie intact) with draft
restore, a different user on the same browser not being
offered the draft, the 48-hour draft boundary on both
sides, stale-CSRF form recovery, and the login lockout
message with its recovery paths; reverse traversal also
covers login and dataset. Track DT seeds an unaccepted
account and walks the beta-accept gate keyboard-only:
sign-in lands on the gate, a partial acceptance shows the
error state with its own traversal bound, ticking both
boxes lands on the dashboard; beta-accept and
pilot-data-terms join the page inventory with tab bounds
and accessibility-tree label checks. A second
step renders the run and share pages through WeasyPrint (when its
venv is present) and asserts the print identity block, margin-box
furniture, and share expiry survive into extracted PDF text.

Local only by construction: the harness always starts its own server
on 127.0.0.1 with a throwaway database and seeds its own account.
There is no option to point it at a deployed instance.

Usage:
    python scripts/rendered_proof.py [--out-dir DIR]
        [--report docs/rendered-proof-report.md] [--json-out FILE]
        [--skip-weasy]

Exit code is nonzero when any defect is found. Engine limits are
stated in the report: headless Chromium emulation is not a real
Windows forced-colors session, a real phone, or a screen reader.
"""

import argparse
import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Viewport matrix (track AQ): desktop, phone, small phone,
# landscape phone, and a 200% zoom equivalent (1280 CSS px at
# 200% zoom lays out as 640 CSS px). Full Tab traversal and the
# whole-page motion scan run where they pay for themselves;
# other viewports cap Tab stops so CI runtime stays bounded.
VIEWPORTS = [
    {"label": "desktop", "width": 1280, "height": 900, "dsf": 1,
     "mobile": False, "fullTabs": True, "motion": True},
    {"label": "phone", "width": 375, "height": 812, "dsf": 2,
     "mobile": True, "fullTabs": True, "motion": True},
    {"label": "small", "width": 320, "height": 700, "dsf": 2,
     "mobile": True},
    {"label": "landscape", "width": 812, "height": 375, "dsf": 2,
     "mobile": True},
    {"label": "zoom200", "width": 640, "height": 450, "dsf": 2,
     "mobile": False},
]
STATE_VIEWPORTS = ["desktop", "small"]
CONTROL_MIN = 44.0
RECOVERY = []  # [dataset_id, run_id], filled by main()
INLINE_LINK_MIN = 24.0

# Blind-spot allowlist (track AV): content the inventory and Tab
# traversal cannot see (shadow DOM, iframes, canvas, ARIA-role
# widgets outside the inventory selector, interactive nodes
# injected by script after load). An entry matches when page,
# kind, and element substring all match; every entry needs a
# reason a reviewer can judge. Empty is the healthy state.
BLIND_SPOT_ALLOWLIST = [
    # {"page": "builder", "kind": "canvas",
    #  "match": "canvas#chart",
    #  "reason": "decorative; data table beside it is inventoried"},
]

# Accessibility-tree pages (track AW): primary controls must
# carry a role and a non-empty, page-unique accessible name.
AX_PAGES = ["landing", "builder", "dataset", "run", "share",
            "beta-accept", "pilot-data-terms"]
# Duplicate-name allowlist: exact page + role + name + count
# with a reason a reviewer can judge, so an allowlisted
# duplicate cannot silently proliferate. Empty is healthy.
AX_DUPLICATE_ALLOWLIST = [
    # {"page": "builder", "role": "button", "name": "Remove",
    #  "count": 3,
    #  "reason": "one per row; row context is the heading"},
]

# Tab-stop bounds (track AZ): recorded full-Tab counts plus
# headroom. A page that grows past its bound fails until a
# person decides the extra stops are worth it and raises it.
# Run 22 to 24 (track JG): the track JF nowrap table headers
# widened two run-page tables past the 375px phone width, so
# Chrome makes each horizontally scrolling table a keyboard
# stop. Those stops are how a keyboard user scrolls the
# table sideways; removing them (tabindex -1) would strand
# the overflowed columns, so the bound records them instead.
TAB_STOP_BOUNDS = {
    "landing": 44, "checker": 42, "share": 8,
    "dashboard": 32, "builder": 160, "dataset": 64,
    "run": 24, "digest": 18, "not-found": 16, "login": 24,
    "expired-share": 4, "empty-dashboard": 27,
    "beta-accept": 26, "pilot-data-terms": 16,
}
# Pages where Shift+Tab reverse traversal is asserted.
REVERSE_PAGES = ["builder", "run", "login", "dataset"]

# Crisis states (track BD): states reached mid-recovery, not
# by URL, with recorded tab-stop bounds like audited pages.
CRISIS_BOUNDS = {
    "expired-form": (15, 24), "lockout": (16, 25),
    "draft-banner": (100, 128),
    # Track DT: partial beta acceptance error state.
    "beta-partial-error": (17, 23),
}
# Recovery controls that must stay keyboard-reachable in each
# crisis state; a bound alone rewards removing them.
CRISIS_REQUIRED = {
    "expired-form": ["Return to your datasets"],
    "lockout": ["Forgot your password?"],
    "draft-banner": ["Restore draft", "Discard draft"],
    "beta-partial-error": ["Accept and continue",
                           "beta terms (version"],
}

CONTRACT = {
    "name": "weekly-orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {"name": "customer_email_address", "type": "string",
         "required": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
        {"name": "ordered_on", "type": "date", "required": True},
        {"name": "notes", "type": "string", "required": False},
    ],
}
DIRTY = (
    "order_id,customer_email_address,amount,ordered_on,notes\n"
    "1,ada@example.com,10,2026-12-01,ok\n"
    "2,grace@example.com,-5,2026-12-02,negative amount row\n"
    "2,not-an-email,7,2026-13-40,"
    "a-very-long-unbroken-note-value-that-must-wrap-somehow-"
    "instead-of-pushing-the-page-sideways-on-a-phone\n"
    "3,,3,2026-12-03,missing email\n"
)


def find_browser():
    """Locate a headless Chromium shell binary, or return None."""
    env = os.environ.get("DATAWATCH_RENDERED_BROWSER")
    candidates = [env] if env else []
    candidates += [shutil.which(name) for name in (
        "chromium", "chromium-browser", "google-chrome",
        "chrome-headless-shell")]
    cache = os.path.expanduser("~/.cache/ms-playwright")
    if os.path.isdir(cache):
        for root, _dirs, files in os.walk(cache):
            for name in files:
                if name in ("headless_shell", "chrome-headless-shell",
                            "chrome"):
                    candidates.append(os.path.join(root, name))
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and \
                os.access(candidate, os.X_OK):
            return candidate
    return None


def seed(db_path, password):
    """Create the proof account, dataset, runs, and share link."""
    import auth
    import monitor
    import store

    store.init_db(db_path)
    user_id = store.create_user(
        db_path, "proof-owner", auth.hash_password(password))
    dataset_id = store.create_dataset(
        db_path, user_id,
        # 63 characters: the frozen state matrix long-name case
        # (docs/uiux-state-matrix.md) is at least 60.
        "Weekly client orders with a deliberately long dataset "
        "name here",
        CONTRACT)
    dataset = store.get_dataset(db_path, dataset_id)
    run_id, _ = monitor.execute_run(
        db_path, dataset, DIRTY,
        "weekly-orders-export-from-client-bookkeeping-"
        "system-2026-12-01-final-v3.csv")
    monitor.execute_run(db_path, dataset, DIRTY.replace("-5", "5"),
                        "orders-fixed.csv")
    store.add_dataset_tags(db_path, dataset_id, user_id, "acme-corp")
    token = secrets.token_urlsafe(32)
    expires = (datetime.datetime.now(datetime.timezone.utc)
               + datetime.timedelta(days=7)).isoformat()
    store.create_share_link(db_path, run_id, token, expires)
    expired_token = secrets.token_urlsafe(32)
    past = (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=1)).isoformat()
    store.create_share_link(db_path, run_id, expired_token, past)
    empty_id = store.create_user(
        db_path, "proof-empty", auth.hash_password(password))
    task_user = store.create_user(db_path, "proof-task",
                                  auth.hash_password(password))
    # Lockout fixture (track BC): a dedicated account the
    # keyboard script locks on purpose, so the lock cannot
    # disturb the task or recovery accounts.
    lockout_id = store.create_user(
        db_path, "proof-lockout", auth.hash_password(password))
    # Admin displacement fixture (track BS): an operator with
    # a support thread and two parked reply versions, so the
    # recovery script can type in the reply box, restore the
    # older version, and prove the typed text was parked.
    import sqlite3

    import pilot
    # Pilot tables and columns are created lazily; run its
    # schema setup so the seed inserts below see every
    # column (discarded_at arrived in track BM).
    pilot._connect(db_path).close()
    admin_id = store.create_user(
        db_path, "proof-admin", auth.hash_password(password))
    # Unaccepted fixture (track DT): marked acceptance-
    # required and deliberately never accepted in the
    # seed, so sign-in lands on the beta-accept gate and
    # the recovery script walks it keyboard-only. The
    # walk accepts at the end, which is fine: the seed
    # database is throwaway per run.
    unaccepted_id = store.create_user(
        db_path, "proof-unaccepted",
        auth.hash_password(password))
    pilot.mark_beta_acceptance_required(
        db_path, unaccepted_id, "proof-unaccepted")
    # Second unaccepted account for the page inventory
    # audit (track DT review): the audit must see the
    # blocked state, not an accepted account variant,
    # and the walk consumes the first account.
    unaccepted2_id = store.create_user(
        db_path, "proof-unaccepted-2",
        auth.hash_password(password))
    pilot.mark_beta_acceptance_required(
        db_path, unaccepted2_id, "proof-unaccepted-2")
    # Beta acceptance gate (track DP): proof accounts accept
    # so the keyboard task can save its dataset.
    for proof_id, proof_name in (
            (user_id, "proof-owner"), (empty_id, "proof-empty"),
            (task_user, "proof-task"),
            (lockout_id, "proof-lockout"),
            (admin_id, "proof-admin")):
        pilot.record_beta_acceptance(
            db_path, proof_id, "proof-seed", proof_name,
            method="seed")
    now = datetime.datetime.now(
        datetime.timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET is_admin=1 WHERE id=?",
            (admin_id,))
        # Track CS: a second real conversation, seeded
        # first so its lower id sorts after the main
        # thread (unhandled first, then id descending),
        # with parked reply versions of its own. The
        # stale-salt hint must show in both real
        # sections, not a cloned section.
        cur = conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (?, 'Second proof support thread',"
            " 'The second checker rejected my file.', ?)",
            (task_user, now))
        second_message_id = cur.lastrowid
        # Track DE: older, middle, and newest park
        # inside one minute, seconds apart. Two older
        # versions then carry restore buttons whose
        # labels share a minute; the version number,
        # seconds, and preview snippet in each label
        # must still tell them apart, and the driver
        # asserts the exact labels are distinct.
        minute = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(minutes=3)).replace(
                second=0, microsecond=0)
        older_at = (
            minute + datetime.timedelta(
                seconds=5)).isoformat()
        middle_at = (
            minute + datetime.timedelta(
                seconds=25)).isoformat()
        newest_at = (
            minute + datetime.timedelta(
                seconds=45)).isoformat()
        for body, parked_at in (
                ("Older second parked reply version.",
                 older_at),
                ("Middle second parked reply version.",
                 middle_at),
                ("Newest second parked reply version.",
                 newest_at)):
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at) VALUES (?, ?, 'reply', ?, ?)",
                (admin_id, second_message_id, body,
                 parked_at))
        # Track DB: parked note versions in the second
        # conversation too, so note restore there is
        # proven to land in its own note box, not only
        # reply restore (track CZ).
        for body, parked_at in (
                ("Older second parked note version.",
                 older_at),
                ("Middle second parked note version.",
                 middle_at),
                ("Newest second parked note version.",
                 newest_at)):
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at) VALUES (?, ?, 'note', ?, ?)",
                (admin_id, second_message_id, body,
                 parked_at))
        cur = conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (?, 'Proof support thread',"
            " 'The checker rejected my file.', ?)",
            (task_user, now))
        message_id = cur.lastrowid
        for body in ("Older parked reply version.",
                     "Newest parked reply version."):
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at) VALUES (?, ?, 'reply', ?, ?)",
                (admin_id, message_id, body, now))
        # Track CD: parked note versions give the page a
        # note restore form, so note preserve fields exist
        # in both orientations (current in the note form,
        # other in the reply form) for the opposite-
        # orientation rescue scenario.
        for body in ("Older parked note version.",
                     "Newest parked note version."):
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " created_at) VALUES (?, ?, 'note', ?, ?)",
                (admin_id, message_id, body, now))
        # Track BZ: a discarded reply version in the undo
        # window adds a second reply preserve field (the
        # discarded undo form) for the same conversation,
        # so clear propagation and cross-form sync can be
        # exercised between the two forms in-browser. The
        # discard time is stamped ahead so a long or
        # retried CI run cannot expire the undo window
        # before the admin steps execute.
        discard_at = (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(minutes=30)).isoformat()
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at, discarded_at)"
            " VALUES (?, ?, 'reply', ?, ?, ?)",
            (admin_id, message_id,
             "Discarded parked reply version.", now,
             discard_at))
        # Track CZ: driver steps find conversations by
        # exact subject heading, so seeded subjects
        # must be unique. Fail the seed loudly here
        # instead of letting a step silently act on
        # the first matching section.
        duplicates = conn.execute(
            "SELECT subject, COUNT(*) AS n"
            " FROM support_messages"
            " GROUP BY subject HAVING n > 1").fetchall()
        if duplicates:
            raise RuntimeError(
                "seeded support subjects must be unique: "
                + ", ".join(
                    f"{subject!r} x{count}"
                    for subject, count in duplicates))
        for subject in ("Proof support thread",
                        "Second proof support thread"):
            count = conn.execute(
                "SELECT COUNT(*) FROM support_messages"
                " WHERE subject = ?",
                (subject,)).fetchone()[0]
            if count != 1:
                raise RuntimeError(
                    f"seeded subject {subject!r} found "
                    f"{count} times, expected once")
        conn.commit()
    # Recovery fixture (track AZ): a failed run with a
    # warning-severity violation the keyboard script
    # acknowledges from the dataset page.
    recovery_id = store.create_dataset(
        db_path, task_user, "Recovery orders", {
            "name": "recovery-orders",
            "columns": [
                {"name": "order_id", "type": "integer",
                 "required": True, "unique": True},
                {"name": "status", "type": "string",
                 "required": True, "severity": "warning",
                 "allowed": ["pending", "paid"]},
                {"name": "amount", "type": "number",
                 "required": True, "min": 0},
                # Negative control: a second warning group that
                # must still offer Acknowledge after the first
                # is acknowledged.
                {"name": "region", "type": "string",
                 "required": True, "severity": "warning",
                 "allowed": ["north", "south"]},
            ]})
    recovery_dataset = store.get_dataset(db_path, recovery_id)
    recovery_run, _ = monitor.execute_run(
        db_path, recovery_dataset,
        "order_id,status,amount,region\n"
        "1,shipped,10,east\n"
        "2,paid,-5,north\n",
        "recovery-orders.csv")
    return (dataset_id, run_id, token, expired_token,
            recovery_id, recovery_run)


def page_inventory(dataset_id, run_id, token, expired_token="x"):
    return [
        {"name": "landing", "path": "/"},
        {"name": "login", "path": "/login"},
        {"name": "checker", "path": "/check"},
        {"name": "share", "path": f"/share/{token}", "pdf": True},
        {"name": "dashboard", "path": "/", "auth": True},
        {"name": "builder", "path": "/datasets/new", "auth": True},
        {"name": "dataset", "path": f"/datasets/{dataset_id}",
         "auth": True},
        {"name": "run", "path": f"/runs/{run_id}", "pdf": True,
         "auth": True},
        {"name": "digest", "path": "/digest", "auth": True},
        # Error and empty states (track AQ), desktop + small.
        {"name": "not-found", "path": "/no-such-page-proof",
         "viewports": STATE_VIEWPORTS},
        {"name": "expired-share",
         "path": f"/share/{expired_token}",
         "viewports": STATE_VIEWPORTS},
        {"name": "empty-dashboard", "path": "/", "auth2": True,
         "viewports": STATE_VIEWPORTS},
        # Track DT: the acceptance gate and the pilot
        # data terms it links to. Beta-accept audits
        # under a second unaccepted account so the
        # blocked state is what gets measured; the
        # walk itself is in the recovery script.
        # Pilot terms are public.
        {"name": "beta-accept", "path": "/beta-accept",
         "auth3": True, "viewports": STATE_VIEWPORTS},
        {"name": "pilot-data-terms",
         "path": "/pilot-data-terms",
         "viewports": STATE_VIEWPORTS},
    ]


def _parse_color(value):
    """Parse rgb()/rgba() into (r, g, b, a) 0-255 / 0-1, or None."""
    if not value:
        return None
    match = re.search(
        r"rgba?\(\s*(\d+)[, ]\s*(\d+)[, ]\s*(\d+)"
        r"(?:[,/]\s*([0-9.]+%?))?\s*\)", value)
    if not match:
        return None
    alpha = match.group(4)
    if alpha is None:
        alpha = 1.0
    elif alpha.endswith("%"):
        alpha = float(alpha[:-1]) / 100
    else:
        alpha = float(alpha)
    return (int(match.group(1)), int(match.group(2)),
            int(match.group(3)), alpha)


def _luminance(rgb):
    def channel(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(foreground, background):
    """WCAG contrast of a CSS color over a CSS background color.

    Semi-transparent foregrounds composite over the background.
    Returns None when either color does not parse.
    """
    fg = _parse_color(foreground)
    bg = _parse_color(background)
    if fg is None or bg is None:
        return None
    alpha = fg[3]
    blended = tuple(
        fg[i] * alpha + bg[i] * (1 - alpha) for i in range(3))
    lo, hi = sorted((_luminance(blended), _luminance(bg)))
    return (hi + 0.05) / (lo + 0.05)


def _text_contrast(sample):
    """WCAG contrast of one text sample over its background layers.

    Layers arrive innermost first; semi-transparent layers
    composite over the ones beneath, and an unclosed stack
    composites over the white browser canvas. Returns None
    when a color does not parse (never guessed).
    """
    fg = _parse_color(sample.get("color"))
    layers = [_parse_color(layer)
              for layer in sample.get("layers") or []]
    if fg is None or not layers or any(
            layer is None for layer in layers):
        return None
    bg = (255.0, 255.0, 255.0)
    for layer in reversed(layers):
        alpha = layer[3]
        bg = tuple(layer[i] * alpha + bg[i] * (1 - alpha)
                   for i in range(3))
    alpha = fg[3] * sample.get("opacity", 1)
    blended = tuple(
        fg[i] * alpha + bg[i] * (1 - alpha) for i in range(3))
    lo, hi = sorted((_luminance(blended), _luminance(bg)))
    return (hi + 0.05) / (lo + 0.05)


def _focus_contrast(stop):
    """Contrast of the focus indicator against the page behind it."""
    background = stop.get("background")
    if not background:
        return None
    has_outline = (stop.get("outlineStyle") not in ("none", "", None)
                   and stop.get("outlineWidth") not in ("0px", "", None))
    if has_outline and stop.get("outlineColor"):
        return contrast_ratio(stop["outlineColor"], background)
    shadow = stop.get("boxShadow") or ""
    if shadow not in ("none", ""):
        return contrast_ratio(shadow, background)
    return None


def _radio_defects(where, group):
    """Judge one radio group's arrow-key exercise steps."""
    defects = []
    name = group["name"]
    count = group["options"]
    start = group["startIndex"]
    steps = group["steps"]
    # Expected focus sequence: start, ArrowDown cycle of length
    # count wrapping to start, ArrowUp to the previous option
    # (wrapping), ArrowDown back to start.
    expected = [start]
    expected += [(start + i) % count
                 for i in range(1, count + 1)]
    expected += [(start - 1) % count, start,
                 (start + 1) % count, start]
    if len(steps) != len(expected):
        defects.append(
            f"{where}: radio group {name!r} exercise recorded "
            f"{len(steps)} steps, expected {len(expected)}")
        return defects
    for step, want in zip(steps, expected):
        if step["focusIndex"] != want:
            defects.append(
                f"{where}: radio group {name!r} {step['key']} "
                f"moved focus to option {step['focusIndex']}, "
                f"expected {want} (arrow keys must cycle every "
                "option and wrap)")
        if not step["focusChecked"]:
            defects.append(
                f"{where}: radio group {name!r} {step['key']} "
                "focused an option without checking it; focus "
                "and selection must move together")
    return defects


def classify(result):
    """Turn one page/width audit into defect strings."""
    defects = []
    audit = result["audit"]
    where = (f"{result['page']} "
             f"@{result.get('viewport', result['width'])}")
    if audit["scrollWidth"] > audit["innerWidth"] + 1:
        defects.append(
            f"{where}: horizontal overflow, scrollWidth "
            f"{audit['scrollWidth']} > viewport {audit['innerWidth']}")
    for item in audit["overflow"]:
        defects.append(
            f"{where}: {item['element']} extends to x={item['right']} "
            f"(viewport {audit['innerWidth']})")
    for item in audit["interactive"]:
        minimum = (INLINE_LINK_MIN if item["kind"] == "inline-link"
                   else CONTROL_MIN)
        if item["height"] < minimum:
            defects.append(
                f"{where}: tap target {item['element']} is "
                f"{item['height']}px tall (minimum {minimum:.0f}px)")
        if item["kind"] == "control" and item["width"] < 24:
            defects.append(
                f"{where}: tap target {item['element']} is only "
                f"{item['width']}px wide (minimum 24px)")
    identity = {
        "not-found": "Error 404",
        "expired-share": "This report is not available",
        "empty-dashboard": "Try the sample bookkeeping file",
        "beta-accept": "Before your first dataset",
        "pilot-data-terms": "synthetic or anonymized files only",
    }.get(result["page"])
    if identity and identity not in audit.get("bodyText", ""):
        defects.append(
            f"{where}: expected state marker {identity!r} not "
            "rendered; the audit may have hit the wrong page")
    if result["page"] == "empty-dashboard" and \
            "Weekly client orders" in audit.get("bodyText", ""):
        defects.append(
            f"{where}: empty dashboard shows the seeded dataset; "
            "second-account session did not switch")
    for item in audit.get("covered", []):
        defects.append(
            f"{where}: primary control {item['element']} is "
            f"covered at its center by {item['hit']}")
    # Non-pixel invariants (track JF): clipped text and text
    # contrast at or above WCAG AA (4.5:1, 3:1 for large text:
    # at least 24px, or at least 18.66px bold).
    for item in audit.get("clippedText", []):
        defects.append(
            f"{where}: text clipped on the {item['axis']} axis in "
            f"{item['element']} (scroll {item['scrollWidth']}x"
            f"{item['scrollHeight']} in client "
            f"{item['clientWidth']}x{item['clientHeight']})")
    # Caps and skips fail visibly: a truncated or skipped
    # audit is incomplete, never a pass (track JF review).
    for key, label in (
            ("clippedTruncated", "clipped-text samples"),
            ("contrastTruncated", "text-contrast samples"),
            ("contrastSkippedBackground",
             "text samples over image or gradient backgrounds")):
        if audit.get(key):
            defects.append(
                f"{where}: audit incomplete, {audit[key]} "
                f"{label} not judged")
    for sample in audit.get("textContrast", []):
        ratio = _text_contrast(sample)
        if ratio is None:
            continue
        large = sample.get("fontSize", 16) >= 24 or (
            sample.get("fontSize", 16) >= 18.66
            and sample.get("fontWeight", 400) >= 700)
        minimum = 3.0 if large else 4.5
        if ratio < minimum:
            defects.append(
                f"{where}: text on {sample['element']} contrasts "
                f"{ratio:.2f}:1 with its background "
                f"(minimum {minimum:.1f}:1)")
    tabs = result["tabs"]
    if not tabs:
        defects.append(f"{where}: Tab traversal reached no element")
    else:
        first = tabs[0]["element"].lower()
        if "skip" not in first:
            defects.append(
                f"{where}: first Tab stop is {tabs[0]['element']}, "
                "not the skip link")
        for stop in tabs:
            has_outline = (stop["outlineStyle"] not in ("none", "")
                           and stop["outlineWidth"] not in ("0px", ""))
            has_shadow = stop["boxShadow"] not in ("none", "")
            if not (has_outline or has_shadow):
                defects.append(
                    f"{where}: no visible focus indicator on "
                    f"{stop['element']}")
            ratio = _focus_contrast(stop)
            if ratio is not None and ratio < 3.0:
                defects.append(
                    f"{where}: focus indicator on "
                    f"{stop['element']} contrasts {ratio:.2f}:1 "
                    "with the background (minimum 3:1)")
            if not stop["inViewport"]:
                defects.append(
                    f"{where}: focused {stop['element']} is outside "
                    "the viewport")
    skip = result.get("skip")
    if not skip:
        defects.append(f"{where}: no skip link to activate")
    elif skip["activeId"] != "main" and skip["hash"] != "#main":
        defects.append(
            f"{where}: skip link activation left focus on "
            f"{skip['activeId']!r} with hash {skip['hash']!r}")
    forced = result["forced"]
    if forced.get("borderlessButtons"):
        defects.append(
            f"{where}: {forced['borderlessButtons']} button(s) lose "
            "their border in forced-colors")
    if not forced["matches"]:
        defects.append(f"{where}: forced-colors emulation did not engage")
    if forced["buttonBorder"] and forced["buttonBorder"].startswith("none"):
        defects.append(
            f"{where}: buttons lose their border in forced-colors")
    if forced["linkDecoration"] and \
            "underline" not in forced["linkDecoration"]:
        defects.append(
            f"{where}: links are not underlined in forced-colors")
    for stop in result["forcedTabs"]:
        has_outline = (stop["outlineStyle"] not in ("none", "")
                       and stop["outlineWidth"] not in ("0px", ""))
        has_shadow = stop["boxShadow"] not in ("none", "")
        if not (has_outline or has_shadow):
            defects.append(
                f"{where}: no focus indicator in forced-colors on "
                f"{stop['element']}")
    motion = result["motion"]
    if motion["matches"] and motion["transitionDuration"]:
        # The reduced-motion block uses the 0.01ms pattern, which
        # computes to 1e-05s; anything at or under a millisecond
        # is motionless for a person.
        durations = []
        for part in motion["transitionDuration"].split(","):
            part = part.strip()
            try:
                durations.append(
                    float(part[:-2]) / 1000 if part.endswith("ms")
                    else float(part[:-1]))
            except ValueError:
                durations.append(1.0)
        if motion.get("maxDurationMs", 0) > 1:
            defects.append(
                f"{where}: some element still animates under "
                f"reduced motion ({motion['maxDurationMs']}ms)")
        elif any(d > 0.001 for d in durations):
            defects.append(
                f"{where}: transitions still run under reduced motion "
                f"({motion['transitionDuration']})")
    print_state = result["print"]
    if print_state["navDisplay"] not in (None, "none"):
        defects.append(
            f"{where}: navigation prints (display "
            f"{print_state['navDisplay']})")
    if result["page"] in ("run", "share") and \
            print_state["identityDisplay"] in (None, "none"):
        defects.append(
            f"{where}: print identity block hidden in print media")
    if result["page"] == "share":
        qr_width = print_state.get("qrWidth")
        # 35mm at CSS reference pixels is about 132px.
        if not qr_width or not 100 <= qr_width <= 170:
            defects.append(
                f"{where}: printed QR code width {qr_width}px, "
                "expected about 132px (35mm)")
    # Traversal completeness (track AT): on full-Tab viewports
    # every tabbable element in the inventory (details expanded)
    # must be reached, unless it carries an allowlist reason
    # such as radio-group arrow-key reachability.
    if result.get("fullTabs"):
        reached = {stop.get("proofId") for stop in tabs}
        unreached = [
            item for item in audit.get("focusable", [])
            if item["tabbable"] and item["id"] not in reached]
        for item in unreached[:10]:
            defects.append(
                f"{where}: Tab traversal never reaches "
                f"{item['element']}")
        if len(unreached) > 10:
            defects.append(
                f"{where}: and {len(unreached) - 10} more "
                "tabbable elements Tab never reaches")
    # Tab-stop bound (track AZ): full-Tab pages must stay
    # within their recorded bound.
    if result.get("fullTabs"):
        bound = TAB_STOP_BOUNDS.get(result["page"])
        if bound is None:
            defects.append(
                f"{where}: no tab-stop bound recorded for "
                "this page; add one to TAB_STOP_BOUNDS")
        elif len(tabs) > bound:
            defects.append(
                f"{where}: {len(tabs)} tab stops exceeds the "
                f"recorded bound of {bound}; the page grew "
                "harder to cross by keyboard")
    # Shift+Tab reverse traversal (track AZ): builder and run
    # must walk backwards through the same stops in reverse.
    if result["page"] in REVERSE_PAGES and \
            result.get("fullTabs"):
        reverse = result.get("reverse")
        if not reverse:
            defects.append(
                f"{where}: Shift+Tab reverse traversal did "
                "not run")
        else:
            forward = reverse["forward"]
            backward = reverse["backward"]
            if backward != forward[-2::-1]:
                defects.append(
                    f"{where}: Shift+Tab sequence {backward} "
                    f"does not reverse the forward stops "
                    f"{forward}")
    # Blind spots (track AV): anything the inventory cannot see
    # must be allowlisted with a reason, never silently missed.
    for item in audit.get("blindSpots", []):
        allowed = any(
            entry["page"] == result["page"]
            and entry["kind"] == item["kind"]
            and entry["match"] == item["element"]
            and len(entry.get("reason", "").strip()) >= 20
            for entry in BLIND_SPOT_ALLOWLIST)
        if not allowed:
            defects.append(
                f"{where}: inventory blind spot, {item['kind']} "
                f"{item['element']} is not inventoried or "
                "traversed; remove it or allowlist it with a "
                "reason in BLIND_SPOT_ALLOWLIST")
    # Radio arrow keys (track AV): the traversal allowlist
    # claims non-stop options are arrow-key reachable. On
    # full-Tab viewports the driver exercises every visible
    # group: ArrowDown must cycle focus and checked together
    # through every option and wrap, ArrowUp must wrap back.
    if result.get("fullTabs") and audit.get("radioGroups"):
        radio = result.get("radio")
        if radio is None:
            defects.append(
                f"{where}: page has radio groups but the "
                "arrow-key exercise did not run")
        else:
            groups = radio["groups"]
            if radio.get("totalGroups", len(groups)) > len(groups):
                defects.append(
                    f"{where}: {radio['totalGroups']} radio "
                    "groups present but only "
                    f"{len(groups)} exercised; the cap must not "
                    "silently truncate coverage")
            exercised = {group["name"] for group in groups}
            for group in audit["radioGroups"]:
                if not group["name"]:
                    defects.append(
                        f"{where}: radio inputs without a name "
                        "form singleton groups that cannot "
                        "arrow-navigate as a set")
                elif group["name"] not in exercised:
                    defects.append(
                        f"{where}: radio group {group['name']!r} "
                        "was not arrow-key exercised")
            for group in groups:
                defects.extend(
                    _radio_defects(where, group))
    # QR decode (track AT): the share desktop audit screenshots
    # the printed code and decodes it from pixels; a missing or
    # mismatched payload is a defect, never a silent skip.
    if result["page"] == "share" and \
            result.get("viewport") == "desktop":
        decode = result.get("qrDecode")
        if not decode:
            defects.append(
                f"{where}: QR decode proof did not run")
        elif not decode.get("payload"):
            defects.append(
                f"{where}: printed QR code did not decode from "
                f"its {decode.get('width')}px screenshot")
        elif decode["payload"] != decode.get("expected"):
            defects.append(
                f"{where}: QR payload {decode['payload']!r} does "
                f"not equal the printed share link "
                f"{decode.get('expected')!r}")
    # Accessibility tree (track AW): primary controls on the
    # core pages must announce a role and a name, and the name
    # must identify the control on its page. A missing tree on
    # an AX page is a defect, never a silent skip.
    if result["page"] in AX_PAGES and \
            result.get("viewport") == "desktop":
        ax = result.get("ax")
        if ax is None:
            defects.append(
                f"{where}: accessibility tree was not captured")
        else:
            seen = {}
            for control in ax:
                if not control["name"]:
                    defects.append(
                        f"{where}: {control['role']} control "
                        "has no accessible name")
                key = (control["role"], control["name"])
                seen[key] = seen.get(key, 0) + 1
            for (role, name), count in sorted(seen.items()):
                if count < 2 or not name:
                    continue
                allowed = any(
                    entry["page"] == result["page"]
                    and entry["role"] == role
                    and entry["name"] == name
                    and entry.get("count") == count
                    and len(entry.get("reason", "").strip()) >= 20
                    for entry in AX_DUPLICATE_ALLOWLIST)
                if not allowed:
                    defects.append(
                        f"{where}: {count} {role} controls share "
                        f"the accessible name {name!r}; a screen "
                        "reader user cannot tell them apart")
    return defects


TASK_STEPS = [
    "find-log-out", "log-out", "focus-username",
    "tab-to-password", "focus-log-in", "sign-in",
    "focus-new-dataset", "open-builder", "focus-template",
    "pick-template", "tab-to-variant", "pick-required-only",
    "focus-use-template", "template-draft",
    "focus-dataset-name", "focus-add-column", "add-column",
    "name-new-column", "focus-save", "save-dataset",
    "focus-file-input", "pick-file", "focus-run-check",
    "read-run-result", "focus-create-share",
    "create-share-link", "focus-revoke", "revoke-share-link",
]


def task_defects(task):
    """Judge the keyboard-only task run (track AW)."""
    if not task or not task.get("steps"):
        return ["keyboard task: did not run"]
    defects = []
    done = {}
    for entry in task["steps"]:
        done[entry["name"]] = entry
        if not entry["ok"]:
            defects.append(
                f"keyboard task: step {entry['name']} failed: "
                f"{entry.get('detail', '')}")
    for name in TASK_STEPS:
        if name not in done:
            defects.append(
                f"keyboard task: step {name} never ran")
    return defects


RECOVERY_STEPS = [
    "wrong-password", "error-summary-link", "fix-password",
    "open-failed-run", "focus-manage-acknowledgements",
    "acknowledge-warning", "builder-duplicate-column",
    "error-link-to-field", "fix-duplicate-column",
    "draft-before-expiry", "session-expired", "relogin",
    "restore-draft",
    # Track BC: true invalidation, shared-browser draft
    # privacy, 48-hour boundary, stale CSRF, login lockout.
    "draft-before-invalidation", "true-session-invalidated",
    "relogin-after-invalidation",
    "restore-after-invalidation",
    "different-user-no-draft", "owner-draft-still-offered",
    "draft-inside-48h", "draft-past-48h-discarded",
    "stale-csrf-message", "stale-csrf-recovery",
    # Track BF: clone double submit replays, notice focused.
    "clone-double-submit-replay", "replay-notice-focus",
    "login-lockout-message", "lockout-reset-link",
    "lockout-other-account-signs-in",
    # Track BS: admin restore parks typed reply text.
    "admin-displacement-parked",
    # Track BW: stale paste clears itself in-browser.
    "admin-stale-paste-cleared",
    # Track BU: admin page tab stops within bound.
    "admin-tab-stops",
    # Track BZ: clear propagation and cross-form sync
    # between two preserve fields in-browser.
    "admin-clear-propagation", "admin-cross-form-sync",
    # Track CB: a different sibling paste survives a
    # clear, and two distinct pastes both park.
    "admin-distinct-clear-kept",
    "admin-distinct-sync-both-parked",
    # Track CD: opposite-orientation note rescue with
    # provenance labels, and cross-tab identical clear.
    "admin-opposite-orientation-rescue",
    "admin-cross-tab-clear",
    # Track CG: undo puts cross-tab cleared text back.
    "admin-cross-tab-undo",
    # Track CH: two real tabs, sender clear crosses via
    # the real storage event, distinct paste survives,
    # undo in the receiving tab restores only there.
    "admin-two-tab-clear", "admin-two-tab-undo",
    # Track CM: a clear addressed to another
    # conversation clears nothing here.
    "admin-cross-tab-isolation",
    # Track CO: a stale-salt signal clears nothing and
    # shows the reload hint.
    "admin-stale-salt-hint",
    # Track CQ: second section, own hint.
    "admin-stale-salt-two-sections",
    # Track CZ: restore in the second conversation
    # lands in its own reply box, main untouched.
    "admin-second-restore",
    # Track DB: note restore in the second
    # conversation, then tab bound on expanded DOM.
    "admin-second-note-restore",
    "admin-post-restore-tab-stops",
    # Track DT: unaccepted account walks the gate.
    "beta-accept-lands", "beta-partial-error",
    "beta-error-traversal", "beta-accept-both",
    "beta-accept-dashboard",
]


def recovery_defects(recovery):
    """Judge the keyboard failure-recovery run (track AZ)."""
    if not recovery or not recovery.get("steps"):
        return ["keyboard recovery: did not run"]
    defects = []
    done = {}
    for entry in recovery["steps"]:
        done[entry["name"]] = entry
        if not entry["ok"]:
            defects.append(
                f"keyboard recovery: step {entry['name']} "
                f"failed: {entry.get('detail', '')}")
    for name in RECOVERY_STEPS:
        if name not in done:
            defects.append(
                f"keyboard recovery: step {name} never ran")
    return defects


def crisis_defects(recovery):
    """Judge crisis-state traversal (track BD).

    Each state must be captured, stay within its tab-stop
    bound, and walk Shift+Tab backwards through the forward
    stops in exact reverse.
    """
    crisis = (recovery or {}).get("crisis") or []
    by_name = {entry.get("name"): entry for entry in crisis}
    defects = []
    for name, (low, bound) in CRISIS_BOUNDS.items():
        entry = by_name.get(name)
        if entry is None:
            defects.append(
                f"crisis {name}: traversal did not run")
            continue
        stops = entry.get("tabStops")
        if not isinstance(stops, int) or stops < 1:
            defects.append(
                f"crisis {name}: no tab stops recorded")
        elif stops > bound:
            defects.append(
                f"crisis {name}: {stops} tab stops exceeds "
                f"the recorded bound of {bound}")
        elif stops < low:
            defects.append(
                f"crisis {name}: {stops} tab stops below "
                f"the recorded floor of {low}; a recovery "
                "control may have been removed")
        elements = " ".join(entry.get("elements") or [])
        for required in CRISIS_REQUIRED.get(name, []):
            if required not in elements:
                defects.append(
                    f"crisis {name}: required stop "
                    f"{required!r} not keyboard-reachable; "
                    f"saw {entry.get('elements')}")
        reverse = entry.get("reverse")
        if not reverse:
            defects.append(
                f"crisis {name}: Shift+Tab reverse traversal "
                "did not run")
        elif reverse["backward"] != reverse["forward"][-2::-1]:
            defects.append(
                f"crisis {name}: Shift+Tab sequence "
                f"{reverse['backward']} does not reverse the "
                f"forward stops {reverse['forward']}")
    return defects


def position_defects(label, pages, needles):
    """Assert identity needles are placed inside the page box.

    pages is [{"mediabox": [x0, y0, x1, y1] or None,
               "runs": [{"text", "x", "y"}]}] from either
    engine. A needle must appear in the positioned runs of one
    page (runs concatenated, whitespace collapsed) with its
    first and last runs inside that page's MediaBox. Text that
    exists in the file but renders off-page fails here even
    though plain text extraction would pass it.
    """
    defects = []
    tolerance = 2.0
    # Normalize each page once: collapsed text plus, per
    # character, the index of the run it came from.
    normalized = []
    for page in pages:
        chars = []
        owners = []
        for index, run in enumerate(page["runs"]):
            for char in run["text"]:
                if char.isspace():
                    if chars and chars[-1] != " ":
                        chars.append(" ")
                        owners.append(index)
                else:
                    chars.append(char)
                    owners.append(index)
        normalized.append(("".join(chars), owners))
    for needle in needles:
        want = re.sub(r"\s+", " ", needle).strip()
        placed = None
        for page, (text, owners) in zip(pages, normalized):
            at = text.find(want)
            if at < 0:
                continue
            span = [page["runs"][index] for index in
                    sorted(set(owners[at:at + len(want)]))]
            placed = (page, span)
            break
        if placed is None:
            defects.append(
                f"{label}: no positioned text run carries "
                f"{needle!r}; on-page visibility unproven")
            continue
        page, span = placed
        box = page.get("mediabox")
        if not box:
            defects.append(
                f"{label}: page carrying {needle!r} has no "
                "MediaBox; on-page visibility unproven")
            continue
        for run in span:
            if not (box[0] - tolerance <= run["x"]
                    <= box[2] + tolerance
                    and box[1] - tolerance <= run["y"]
                    <= box[3] + tolerance):
                defects.append(
                    f"{label}: {needle!r} is placed at "
                    f"({run['x']}, {run['y']}), outside the "
                    f"page box {box}")
    return defects


def check_chromium_pdfs(out_dir, token):
    """Assert identity text in Chromium print-to-PDF output.

    Returns (entries, defects). Text comes from the stdlib
    extractor in scripts/pdf_text.py; whitespace is normalized
    because PDF chunks split words across layout runs.
    """
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    from pdf_text import extract_positions, extract_text

    expect_common = [
        "Weekly client orders",
        "Verification code",
        "Printed",
        "Page 1 of",
        "DataWatch report",
    ]
    entries = []
    defects = []
    codes = {}
    for label, extra in (
            ("run", []),
            ("share", ["Share link", "expires",
                       "Scan to open this share link"])):
        path = os.path.join(out_dir, f"{label}-chromium.pdf")
        if not os.path.isfile(path):
            defects.append(
                f"chromium {label}: print-to-PDF missing")
            continue
        with open(path, "rb") as handle:
            text = extract_text(handle.read())
        flat = re.sub(r"\s+", " ", text)
        missing = [needle for needle in expect_common + extra
                   if needle not in flat]
        code = re.search(r"DW-[A-Z2-7]{4}-[A-Z2-7]{4}", flat)
        codes[label] = code.group(0) if code else None
        if not code:
            missing.append("DW- verification code")
        if not re.search(r"Printed \d{4}-\d{2}-\d{2}", flat):
            missing.append("print date")
        if label == "share" and token not in flat.replace(" ", ""):
            missing.append("share link token")
        # On-page visibility (track AV): identity needles must
        # sit inside the page box, not merely exist in the file.
        with open(path, "rb") as handle:
            positioned = extract_positions(handle.read())
        identity = ["Weekly client orders", "Verification code"]
        if codes[label]:
            identity.append(codes[label])
        if label == "share":
            identity += ["Share link", token]
        defects.extend(position_defects(
            f"chromium {label}", positioned, identity))
        entries.append({
            "label": label,
            "pages": text.count("\f") + 1 if text else 0,
            "text_chars": len(text),
            "code": codes[label],
            "missing": missing,
            "positioned_runs": sum(
                len(page["runs"]) for page in positioned),
        })
        for needle in missing:
            defects.append(
                f"chromium {label}: PDF text missing {needle!r}")
    if codes.get("run") and codes.get("share") and \
            codes["run"] != codes["share"]:
        defects.append(
            "chromium: run and share PDFs carry different "
            f"verification codes ({codes['run']} vs "
            f"{codes['share']})")
    return entries, defects


def run_browser(browser, base, pages, out_dir, password):
    profile = tempfile.mkdtemp(prefix="dw-proof-profile-")
    proc = subprocess.Popen(
        [browser, "--headless", "--disable-gpu", "--no-sandbox",
         "--disable-dev-shm-usage", "--remote-debugging-port=0",
         f"--user-data-dir={profile}", "about:blank"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        ws_url = None
        deadline = time.time() + 30
        while time.time() < deadline:
            line = proc.stderr.readline()
            if not line:
                break
            match = re.search(r"(ws://\S+)", line)
            if match:
                ws_url = match.group(1)
                break
        if not ws_url:
            raise RuntimeError("browser did not announce a DevTools URL")
        config = {
            "browserWs": ws_url,
            "base": base,
            "username": "proof-owner",
            "username2": "proof-empty",
            "taskUsername": "proof-task",
            "lockoutUsername": "proof-lockout",
            "adminUsername": "proof-admin",
            "unacceptedUsername": "proof-unaccepted",
            "unaccepted2Username": "proof-unaccepted-2",
            "taskCsv": os.path.join(out_dir, "keyboard-proof.csv"),
            "recoveryDatasetId": RECOVERY[0],
            "recoveryRunId": RECOVERY[1],
            "axPages": AX_PAGES,
            "taskOnly": os.environ.get(
                "DATAWATCH_RENDERED_TASK_ONLY") == "1",
            "axOnly": os.environ.get(
                "DATAWATCH_RENDERED_AX_ONLY") == "1",
            "password": password,
            "pages": pages,
            "viewports": VIEWPORTS,
            "outDir": out_dir,
            "screenshotDir": out_dir,
        }
        with open(config["taskCsv"], "w") as handle:
            handle.write("Customer,proof_note\n"
                         "Acme Corp,first delivery\n"
                         "Globex,second delivery\n")
        config_path = os.path.join(out_dir, "driver-config.json")
        # The config carries the per-run seeded password.
        fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(config, handle)
        node = shutil.which("node")
        if not node:
            raise RuntimeError("node is required for the CDP driver")
        done = subprocess.run(
            [node, os.path.join(REPO, "scripts",
                                "rendered_proof_driver.js"), config_path],
            capture_output=True, text=True,
            timeout=int(os.environ.get(
                "DATAWATCH_RENDERED_DRIVER_TIMEOUT", "600")))
        if done.returncode != 0:
            raise RuntimeError(
                f"driver failed: {done.stderr.strip()[-2000:]}")
        return json.loads(done.stdout)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


def run_weasy(app, dataset_id, run_id, token, out_dir, password):
    """Render run/share HTML through WeasyPrint; assert PDF text."""
    python = os.path.expanduser("~/workspace/.venvs/weasyprint/bin/python")
    if not os.path.isfile(python):
        return None, "WeasyPrint venv not present; step skipped"
    # The browser step already proved the real login form; this
    # client only fetches HTML for the PDF step.
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post("/login", data={"username": "proof-owner",
                                "password": password})
    run_html = client.get(f"/runs/{run_id}").get_data(as_text=True)
    share_html = app.test_client().get(
        f"/share/{token}").get_data(as_text=True)
    code = re.search(r"DW-[A-Z2-7]{4}-[A-Z2-7]{4}", run_html)
    expect_common = [
        "Weekly client orders",
        "Verification code",
        code.group(0) if code else "DW-",
        "Printed",
        "Page 1 of",
        "DataWatch report",
    ]
    manifest = []
    for label, html, extra in (
            ("run", run_html, []),
            ("share", share_html,
             ["Share link:", "expires", "Scan to open this share link"])):
        html_path = os.path.join(out_dir, f"{label}-weasy.html")
        # Point asset URLs at the repo files so WeasyPrint loads
        # the real stylesheet instead of a missing /static path.
        html = re.sub(r'(href|src)="/static/([^"?]+)(\?[^"]*)?"',
                      r'\1="file://' + REPO + r'/static/\2"', html)
        with open(html_path, "w") as handle:
            handle.write(html)
        manifest.append({
            "label": label,
            "html_path": html_path,
            "base_url": "file://" + REPO + "/",
            "pdf_path": os.path.join(out_dir, f"{label}-weasy.pdf"),
            "expect": expect_common + extra,
        })
    manifest_path = os.path.join(out_dir, "weasy-manifest.json")
    with open(manifest_path, "w") as handle:
        json.dump(manifest, handle)
    done = subprocess.run(
        [python, os.path.join(REPO, "scripts",
                              "rendered_proof_weasy.py"), manifest_path],
        capture_output=True, text=True, timeout=300)
    if not done.stdout.strip():
        return None, f"WeasyPrint step failed: {done.stderr.strip()[-500:]}"
    return json.loads(done.stdout)["results"], None


def write_report(path, browser_name, results, defects, weasy,
                 weasy_note, chromium_pdf=None, task=None,
                 recovery=None):
    today = datetime.date.today().isoformat()
    lines = [
        "# Rendered accessibility checks (sampled)",
        "",
        f"Generated {today} by `scripts/rendered_proof.py` against a",
        "scratch loopback instance with seeded data (long dataset",
        "name, dirty run with violations, share link). Engine:",
        f"{browser_name} headless shell via the DevTools protocol,",
        "plus WeasyPrint for print-to-PDF text proof.",
        "",
        "## What was checked",
        "",
        "- Pages: landing, login, checker, share (logged out), dashboard,",
        "  builder, dataset, run, digest (logged in) at desktop",
        "  1280px, phone 375px, small 320px, landscape 812x375,",
        "  and 200% zoom (640 CSS px); 404, expired share,",
        "  empty dashboard, beta-accept, and pilot-data-terms",
        "  states at desktop and 320px.",
        "- Horizontal overflow: document scroll width and every",
        "  element extending past the viewport outside a scrollable",
        "  ancestor.",
        "- Tap targets: controls at least 44px tall (label box for",
        "  checkbox and radio), inline prose links at least 24px.",
        "- Hit-testing: primary controls receive the tap at their",
        "  center (elementFromPoint), not covered by sticky bars.",
        "- Focus indicator contrast at least 3:1 against the",
        "  background behind the focused element.",
        "- Clipped text: no element with its own text hides part",
        "  of it behind overflow hidden or clip (form fields and",
        "  designed ellipsis with a title are exempt).",
        "- Text contrast at or above WCAG AA: 4.5:1, 3:1 for",
        "  large text, measured on computed color over the",
        "  effective background layers (disabled controls and",
        "  image or gradient backgrounds are not judged).",
        "- Keyboard: real Tab-key traversal, skip link first, every",
        "  stop shows an outline or shadow indicator and sits in the",
        "  viewport. Details sections are expanded first, and on",
        "  desktop and phone every tabbable element must be reached",
        "  or carry an allowlist reason (radio groups are reached",
        "  with arrow keys after one Tab stop).",
        "- Radio arrow keys: every visible radio group is exercised",
        "  for real on desktop and phone. ArrowDown must cycle",
        "  focus and checked together through every option and",
        "  wrap; ArrowUp must wrap back. This proves the traversal",
        "  allowlist reason instead of assuming it.",
        "- Inventory blind spots: shadow DOM, iframes, canvas,",
        "  ARIA-role widgets outside the inventory selector, and",
        "  interactive nodes injected by script after load fail",
        "  the proof unless allowlisted with a reason.",
        "- QR decode: the printed share QR code is screenshotted",
        "  under print emulation and decoded from pixels with the",
        "  vendored jsQR; the payload must equal the printed link.",
        "- Chromium PDF text: identity block, verification code,",
        "  print date and page furniture, share expiry,",
        "  extracted with the stdlib parser in scripts/pdf_text.py.",
        "- PDF on-page visibility: identity text runs carry page",
        "  coordinates in both engines (Chromium through the",
        "  stdlib parser's matrix tracking, WeasyPrint through",
        "  pypdf) and must sit inside the page MediaBox, so text",
        "  rendered off-page cannot pass on presence alone.",
        "- Forced-colors emulation: media engages, buttons keep a",
        "  border, links underlined, focus indicator present.",
        "- Reduced-motion emulation: button transitions compute to",
        "  zero duration.",
        "- Print media: navigation hidden, identity block visible on",
        "  run and share; Chromium print-to-PDF produced for both.",
        "- Accessibility tree: primary controls on landing,",
        "  builder, dataset, run, share, beta-accept, and",
        "  pilot-data-terms announce a role and a page-unique",
        "  name in Chromium's tree.",
        "- Shift+Tab reverse traversal on builder, run, login,",
        "  and dataset must walk the forward stops in exact",
        "  reverse, and every",
        "  page stays within its recorded tab-stop bound.",
        "- Keyboard failure recovery: wrong password, builder",
        "  validation error (summary focused, link jumps to",
        "  the field), failed check acknowledged, and session",
        "  expiry with builder draft restore after re-login.",
        "- Crisis states (track BD): expired-form, lockout, and",
        "  draft-banner states walk forward and Shift+Tab",
        "  backwards in exact reverse within recorded tab-stop",
        "  bounds. Track DT adds the partial beta acceptance",
        "  error state, and the unaccepted-account walk: sign-in",
        "  lands on the gate, one box ticked shows the error,",
        "  both boxes ticked lands on the dashboard.",
        "- True expiry and lockout (track BC): password changed",
        "  in a second session invalidates this browser session",
        "  server-side (cookie intact) and the draft restores",
        "  after re-login; a different user on the same browser",
        "  is not offered the draft and the owner still is; a",
        "  draft just inside 48 hours is offered and one just",
        "  past it is discarded; a stale-CSRF submit lands on a",
        "  focused expired-form page and recovers through the",
        "  draft; five wrong passwords lock the account with a",
        "  focused message, the reset link is reachable, and",
        "  another account still signs in.",
        "- Keyboard-only task: sign in, create a dataset from a",
        "  vendor template, add a contract column with the",
        "  add-row button, save, upload through the file picker,",
        "  read the run result, create and revoke a share link,",
        "  with focus asserted after every step.",
        "- WeasyPrint PDF text: identity block, verification code,",
        "  server print date, margin-box page furniture, share link",
        "  with expiry and QR caption.",
        "",
        "## Results",
        "",
        f"{len(results)} page-viewport combinations run.",
        "Zero defects below means",
        "zero defects found by these checks in the combinations",
        "run, not a claim that the pages are defect-free.",
        "",
    ]
    for result in results:
        page_defects = [d for d in defects
                        if d.startswith(
                            f"{result['page']} "
                            f"@{result.get('viewport', result['width'])}")]
        status = "PASS" if not page_defects else \
            f"{len(page_defects)} defect(s)"
        focusable = result["audit"].get("focusable", [])
        tabbable = [item for item in focusable if item["tabbable"]]
        reached = {stop.get("proofId") for stop in result["tabs"]}
        lines.append(
            f"- {result['page']} "
            f"@{result.get('viewport', result['width'])}: {status}; "
            f"{len(result['tabs'])} tab stops reaching "
            f"{sum(1 for item in tabbable if item['id'] in reached)}"
            f"/{len(tabbable)} tabbable elements "
            f"({len(focusable) - len(tabbable)} allowlisted), "
            f"{len(result['audit']['interactive'])} interactive "
            f"elements, scrollWidth "
            f"{result['audit']['scrollWidth']}/"
            f"{result['audit']['innerWidth']}")
        for group in (result.get("radio") or {}).get(
                "groups", []):
            lines.append(
                f"  radio {group['name']}: {group['options']} "
                "options arrow-key cycled with wrap, focus and "
                "checked together")
        blind = result["audit"].get("blindSpots", [])
        if blind:
            lines.append(
                f"  blind spots: {len(blind)} "
                f"({', '.join(sorted({b['kind'] for b in blind}))})")
        decode = result.get("qrDecode")
        if decode:
            lines.append(
                f"  QR decode: payload matches printed share link "
                f"({decode['width']}px screenshot)"
                if decode.get("payload") == decode.get("expected")
                else f"  QR decode: payload {decode.get('payload')!r}"
                f" vs expected {decode.get('expected')!r}")
    lines += ["", "## Keyboard-only task completion", ""]
    if task and task.get("steps"):
        for entry in task["steps"]:
            detail = (entry.get("detail") or "").replace(
                " \u2014 ", ": ")
            lines.append(
                f"- {entry['name']}: "
                f"{'ok' if entry['ok'] else 'FAILED'}"
                + (f" ({detail})" if detail else ""))
    else:
        lines.append("- not run")
    lines += ["", "## Keyboard failure recovery", ""]
    if recovery and recovery.get("steps"):
        for entry in recovery["steps"]:
            detail = (entry.get("detail") or "").replace(
                " \u2014 ", ": ")
            lines.append(
                f"- {entry['name']}: "
                f"{'ok' if entry['ok'] else 'FAILED'}"
                + (f" ({detail})" if detail else ""))
    else:
        lines.append("- not run")
    lines += ["", "## Defects", ""]
    if defects:
        lines += [f"- {d}" for d in defects]
    else:
        lines.append(
            "None found by these checks in this run.")
    lines += [
        "",
        "## Defects this proof found and fixed (first run)",
        "",
        "- Dataset page laid out 664px wide on a 375px phone: the",
        "  trend chart SVG carries a fixed 640px width and had no",
        "  max-width cap. Fixed with an svg max-width rule.",
        "- Tap targets under the floor: brand link 30-36px, footer",
        "  links 41px, summary toggles 24px, checkbox and radio",
        "  labels 23-26px, tag-remove button 36px, inline prose",
        "  and list links 16-17px. All raised to 44px controls and",
        "  24px inline links.",
        "- Forced-colors: the borderless logout and tag-remove",
        "  buttons outranked the forced-colors button border rule",
        "  and lost their boundary. Selectors added there.",
        "- Track AQ extensions (320px, landscape, 200% zoom, 404,",
        "  expired share, empty dashboard, hit-testing, focus",
        "  contrast) found: share-page focus ring at 2.63:1 on",
        "  the light share background (now button teal, CanvasText",
        "  in forced colors); expired-share page had no skip link",
        "  or main landmark (added); scrollable tables are",
        "  keyboard-focusable in Chromium but had a 1.14:1 default",
        "  ring (now the brand ring). The proof runs in CI",
        "  through the test suite; see docs/rendered-proof-ci.md.",
        "",
        "## WeasyPrint print-to-PDF",
        "",
    ]
    if weasy:
        for entry in weasy:
            missing = entry["missing"]
            lines.append(
                f"- {entry['label']}: {entry['pages']} page(s), "
                f"{entry['text_chars']} extracted characters, "
                + ("all expected strings present" if not missing
                   else f"missing: {missing}"))
    else:
        lines.append(f"- {weasy_note}")
    lines += ["", "## Chromium print-to-PDF text", ""]
    if chromium_pdf:
        for entry in chromium_pdf:
            lines.append(
                f"- {entry['label']}: {entry['pages']} page(s), "
                f"{entry['text_chars']} extracted characters, "
                f"verification code {entry['code']}, "
                + ("all expected strings present"
                   if not entry["missing"]
                   else f"missing: {entry['missing']}"))
    else:
        lines.append("- not run")
    lines += [
        "",
        "## Honest engine limits",
        "",
        "- Headless Chromium forced-colors emulation is not a real",
        "  Windows High Contrast session; system color values are",
        "  Chromium defaults, not a user's theme.",
        "- 375px device emulation is not a real phone: no real",
        "  touch, no mobile browser chrome, no iOS Safari quirks.",
        "- Tab traversal and the keyboard task prove",
        "  reachability, a visible indicator, and task",
        "  completion; they do not prove screen-reader",
        "  announcement quality or reading order sense. The",
        "  file picker step uses CDP file-chooser interception,",
        "  not an operating-system dialog.",
        "- QR decode uses a screenshot under print emulation at",
        "  desktop width, decoded by jsQR; a physical printout",
        "  scanned by a phone camera, real-printer scaling, and",
        "  Safari or Firefox printing are still unproven. The",
        "  printed page states link expiry and that anyone",
        "  holding it can open the report until then.",
        "- Margin-box furniture is asserted in both WeasyPrint and",
        "  Chromium PDF text. Chromium renders margin boxes and",
        "  counters but not string-set, so the margin title and",
        "  date are WeasyPrint-only; the identity block carries a",
        "  paper-only print date line so Chromium printouts are",
        "  dated too. Other print engines may omit furniture.",
        "- Traversal completeness covers elements present in the",
        "  DOM with details expanded. Interactive nodes injected",
        "  by script after load are flagged as blind spots. The",
        "  keyboard task exercises the builder add-row button",
        "  for real; other action-triggered injection (add-rule,",
        "  add-list, promote) is not exercised.",
        "- PDF positions are text-run origins inside the page box",
        "  (CropBox where present); they do not prove glyphs are",
        "  not clipped by a clipping path, covered by later",
        "  paint, rendered invisible (rendering mode, opacity,",
        "  optional content), or colored to match the paper.",
        "- Accessibility-tree assertions cover primary-control",
        "  roles and names on five pages at desktop width. They",
        "  are not a screen-reader session: announcement order,",
        "  states, relationships, and live-region timing in a",
        "  real reader (VoiceOver, NVDA, JAWS) are unproven.",
        "- Radio exercise focuses the group programmatically;",
        "  that Tab reaches the group's stop is proven by the",
        "  traversal completeness check. Shift+Tab reverse",
        "  traversal is asserted on builder and run from a",
        "  programmatically focused stop; exit past the first",
        "  stop into browser chrome is not exercised.",
        "- Session expiry is proven two ways: clearing cookies,",
        "  and true server-side invalidation by changing the",
        "  password in a second session while this browser's",
        "  cookie stays intact. Waiting out a real session",
        "  lifetime is still not exercised. The stale-CSRF step",
        "  tampers the token to simulate an expired form rather",
        "  than waiting out the token lifetime. The recovery",
        "  scripts are still an emulated browser, not a",
        "  screen-reader session, and lockout recovery proves",
        "  the message, reset link, and other-account sign-in,",
        "  not waiting out the 15-minute lock.",
        "",
    ]
    with open(path, "w") as handle:
        handle.write("\n".join(lines))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir")
    parser.add_argument("--report",
                        default=os.path.join(
                            REPO, "docs", "rendered-proof-report.md"))
    parser.add_argument("--json-out")
    parser.add_argument("--skip-weasy", action="store_true")
    args = parser.parse_args()

    # Subset flags are a local iteration aid. In CI they would
    # silently shrink the gate, so refuse them there.
    if os.environ.get("CI") and (
            os.environ.get("DATAWATCH_RENDERED_TASK_ONLY") == "1"
            or os.environ.get("DATAWATCH_RENDERED_AX_ONLY") == "1"):
        print("subset flags are not allowed in CI",
              file=sys.stderr)
        return 2
    browser = find_browser()
    if not browser:
        print("no headless Chromium found; set "
              "DATAWATCH_RENDERED_BROWSER", file=sys.stderr)
        return 2
    out_dir = args.out_dir or tempfile.mkdtemp(prefix="dw-proof-")
    os.makedirs(out_dir, exist_ok=True)

    os.environ["DATAWATCH_NO_SCHEDULER"] = "1"
    from app import create_app
    from werkzeug.serving import make_server

    db_path = os.path.join(out_dir, "proof.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    app = create_app(db_path=db_path)
    password = secrets.token_urlsafe(24)
    (dataset_id, run_id, token, expired,
     recovery_id, recovery_run) = seed(db_path, password)
    RECOVERY.extend([recovery_id, recovery_run])
    server = make_server("127.0.0.1", 0, app, threaded=True)
    base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = run_browser(browser, base,
                              page_inventory(dataset_id, run_id, token, expired),
                              out_dir, password)
    finally:
        server.shutdown()
    results = payload["results"]
    defects = []
    for result in results:
        defects.extend(classify(result))
    defects.extend(task_defects(payload.get("task")))
    defects.extend(recovery_defects(payload.get("recovery")))
    defects.extend(crisis_defects(payload.get("recovery")))
    chromium_pdf, pdf_defects = check_chromium_pdfs(out_dir, token)
    defects.extend(pdf_defects)

    weasy, weasy_note = (None, "skipped by flag") if args.skip_weasy \
        else run_weasy(app, dataset_id, run_id, token, out_dir,
                       password)
    if weasy:
        code = next((entry["code"] for entry in chromium_pdf
                     if entry.get("code")), None)
        for entry in weasy:
            for missing in entry["missing"]:
                defects.append(
                    f"weasy {entry['label']}: PDF text missing "
                    f"{missing!r}")
            # On-page visibility (track AV), WeasyPrint engine.
            identity = ["Weekly client orders",
                        "Verification code"]
            if code:
                identity.append(code)
            if entry["label"] == "share":
                identity += ["Share link", token]
            defects.extend(position_defects(
                f"weasy {entry['label']}",
                entry.get("positioned", []), identity))
            entry["positioned_runs"] = sum(
                len(page["runs"])
                for page in entry.get("positioned", []))
            # Positioned runs are proof input, not summary bulk.
            entry.pop("positioned", None)
    elif weasy_note and "skipped" not in weasy_note:
        defects.append(weasy_note)

    os.makedirs(os.path.dirname(args.report), exist_ok=True)
    write_report(args.report, payload["browser"], results, defects,
                 weasy, weasy_note, chromium_pdf,
                 task=payload.get("task"),
                 recovery=payload.get("recovery"))
    summary = {
        "browser": payload["browser"],
        "pages": len(results),
        "defects": defects,
        "chromium_pdf": chromium_pdf,
        "task": payload.get("task"),
        "recovery": payload.get("recovery"),
        "weasy": weasy,
        "out_dir": out_dir,
        "report": args.report,
    }
    if args.json_out:
        with open(args.json_out, "w") as handle:
            json.dump(summary, handle, indent=2)
    print(json.dumps(summary, indent=2))
    return 1 if defects else 0


if __name__ == "__main__":
    raise SystemExit(main())
