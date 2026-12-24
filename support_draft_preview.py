"""Support draft preview and restore-label text (track OA).

Extracted verbatim from support_draft_display.py (the
list preview, the accessible restore-button label
preview, and the parked-time label) with no behavior
change. support_draft_display.py re-exports every moved
name so existing callers are unchanged, and this module
is the patch target for the moved names. The moved
functions pickle under this module path; old pickles
resolve through the re-export. No application module
uses pickle at runtime (tests only, in-process), so no
function pickles persist across a deploy.
"""

import datetime

# Older versions list a short preview, not the full body,
# so five versions cannot make the admin page endless.
DRAFT_PREVIEW_CHARS = 200
DRAFT_PREVIEW_LINES = 2
# Accessible-name preview for restore buttons (track DE):
# first words only, so the name stays short enough to
# hear while still telling same-minute versions apart.
DRAFT_LABEL_PREVIEW_CHARS = 60


def _draft_preview(body):
    """First lines of a version, for list display (track BM)."""
    lines = body.splitlines() or [body]
    preview = "\n".join(lines[:DRAFT_PREVIEW_LINES])
    if len(preview) > DRAFT_PREVIEW_CHARS:
        preview = preview[:DRAFT_PREVIEW_CHARS].rstrip()
    truncated = preview != body
    if truncated:
        preview += " ..."
    return preview, truncated


def _draft_label_preview(body):
    """First words of a version for its restore name.

    Whitespace collapses to single spaces and the result
    is capped, so a long or multi-line draft cannot make
    an endless accessible name (track DE). Escaping is
    the template's job (Jinja autoescape).
    """
    cleaned = "".join(
        ch for ch in (body or "")
        if ch.isprintable() or ch.isspace())
    # Bidi overrides can spoof an accessible name;
    # drop them and other format controls.
    cleaned = "".join(
        ch for ch in cleaned
        if ch not in "\u202a\u202b\u202c\u202d\u202e"
        "\u2066\u2067\u2068\u2069\ufeff")
    words = cleaned.split()
    if not words:
        return "(empty version)"
    preview = ""
    for word in words:
        candidate = word if not preview else (
            preview + " " + word)
        if len(candidate) > DRAFT_LABEL_PREVIEW_CHARS:
            break
        preview = candidate
    if not preview:
        preview = words[0][:DRAFT_LABEL_PREVIEW_CHARS]
    if preview != " ".join(words):
        preview += " ..."
    return preview


def _draft_label_time(created_at):
    """Parked time for a restore name, normalized UTC.

    Stored stamps are UTC ISO, but a legacy or offset
    stamp must not be silently mislabeled UTC, so parse
    and convert; unparseable values say so plainly
    instead of garbling (track DE review).
    """
    try:
        parked = datetime.datetime.fromisoformat(
            str(created_at))
    except (TypeError, ValueError):
        return "time not recorded"
    if parked.tzinfo is None:
        parked = parked.replace(
            tzinfo=datetime.timezone.utc)
    return parked.astimezone(
        datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC")
