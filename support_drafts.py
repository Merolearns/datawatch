"""Support draft parking and restore (track EO).

Extracted verbatim from support_routes.py (draft versions,
discard/undo, displaced-text parking, carry rescue, restore
focus flash, draft previews and listings) with no behavior
change. support_routes.py re-exports every moved name so
existing callers are unchanged; routes stay in
support_routes.py. The secret-redaction patterns and the UTC
clock helper moved with the slice because draft parking
redacts before storage; support_routes re-exports those too.
purge_expired_drafts moved to support_draft_purge.py in
track SQ, binding the support schema connection from
support_schema; support_routes re-exports it. Draft display and
listing helpers moved to support_draft_display.py in
track HI and are re-exported here. Draft parking storage
moved to support_draft_parking.py in track JB and is
re-exported here; displaced-text carry rescue stays.
"""

from flask import request

# Draft display and listing helpers live in
# support_draft_display.py (track HI); re-exported here so
# every existing caller is unchanged. Patch
# support_draft_display for the moved names.
from support_draft_display import (  # noqa: F401
    DRAFT_LABEL_PREVIEW_CHARS,
    DRAFT_MAX_AGE_DAYS,
    DRAFT_PREVIEW_CHARS,
    DRAFT_PREVIEW_LINES,
    DRAFT_SOURCES,
    DRAFT_UNDO_MINUTES,
    _annotate_draft,
    _discarded_drafts,
    _draft_label_preview,
    _draft_label_time,
    _draft_preview,
    _flash_restore_focus,
    _form_draft_id,
    _now,
    _operator_drafts,
    _pop_restore_focus,
)

# Draft parking storage lives in support_draft_parking.py
# (track JB); re-exported here so every existing caller is
# unchanged. Patch support_draft_parking for moved names.
from support_draft_parking import (  # noqa: F401
    DRAFT_DISCARDED_CAP,
    DRAFT_VERSION_CAP,
    MAX_BODY,
    _SECRET_PATTERNS,
    _cap_discarded,
    _clear_draft,
    _discard_draft,
    _draft_versions_left,
    _next_draft_stamp,
    _save_draft,
    _undiscard_draft,
    redact_secrets,
)


def _park_displaced(conn, operator_user_id, message_id, kind,
                    current_body, source=None):
    """Park unsaved form text before restore/undo (track BQ).

    Restoring a version replaces what the form shows, so
    text typed but never parked would be lost on reload.
    When the current text differs from every stored live
    version it is parked first, so nothing typed is lost.
    Returns (state, evicted): state is "parked", "kept"
    when the text already matches a stored version, or
    None when there was no text.
    """
    body = (current_body or "").strip()[:MAX_BODY]
    if not body:
        return None, 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    redacted = redact_secrets(body)
    live = [r[0] for r in conn.execute(
        "SELECT body FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL",
        (operator_user_id, message_id, kind))]
    if redacted in live:
        # Already stored: still note the rescue source on
        # a version that has none, so the list can say
        # where the text also turned up (track CD).
        if source and source != "main":
            # The also-found note may replace a plain
            # main-box label: it says more. It never
            # replaces a rescue label already recorded.
            conn.execute(
                "UPDATE support_drafts SET source=?"
                " WHERE operator_user_id=? AND message_id=?"
                " AND kind=? AND body=?"
                " AND (source IS NULL OR source='main')"
                " AND discarded_at IS NULL",
                ("also-" + source, operator_user_id,
                 message_id, kind, redacted))
        return "kept", 0
    evicted = _save_draft(
        conn, operator_user_id, message_id, kind, body,
        source=source)
    return "parked", evicted


# Distinct pastes rescued from other sections ride as
# extra fields (track CB). The page has at most a handful
# of preserve fields per kind; cap what one submit can
# park so a crafted form cannot evict real versions in
# bulk.
MAX_EXTRA_CARRY = 3


# Codes a form may submit (track CG): the also-found
# codes are server-derived only, so a crafted form
# naming one falls back like any other unknown code.
DRAFT_SOURCE_CODES = frozenset(
    ("main", "discarded", "older", "preserve", "other"))


def _count_source_fallback(conn):
    """Count one fallback to the "other" source (track CG).

    Aggregate only: no text, submitted code, or operator
    is stored, so the counter can never leak what a
    crafted or buggy form sent.
    """
    conn.execute(
        "INSERT INTO support_source_fallback_counter"
        " (id, total, last_at) VALUES (1, 1, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " total = total + 1, last_at = excluded.last_at",
        (_now().isoformat(),))

def _park_both_kinds(conn, operator_user_id, message_id, kind):
    """Park unsaved text from both boxes (track BU).

    Restoring or undoing one kind reloads the page, so
    unsaved text in the other kind box would be lost too.
    The form carries current_body for the restored kind and
    other_body for the other kind. Distinct pastes left in
    other sections ride as extra_current_body and
    extra_other_body fields and park as their own versions
    (track CB), so two different texts for one kind both
    survive. Returns (displaced, already, evicted):
    displaced is None, the one kind parked, or "both" when
    both kinds had unsaved text.
    """
    other = "note" if kind == "reply" else "reply"
    states = {}
    evicted = 0
    extra_parked = 0
    for park_kind, field in ((kind, "current_body"),
                             (other, "other_body")):
        # Extras park first, main text last, so eviction
        # at the version cap cannot drop the operator's
        # most current text within the same submit; a
        # main text whose stored match was evicted by an
        # extra simply parks as a new version.
        extras = request.form.getlist(
            "extra_" + field)[:MAX_EXTRA_CARRY]
        extra_sources = request.form.getlist(
            "extra_" + field + "_source")[:MAX_EXTRA_CARRY]
        bodies = extras + [request.form.get(field, "")]
        kind_states = []
        for index, body in enumerate(bodies):
            if index < len(extras):
                code = (extra_sources[index]
                        if index < len(extra_sources) else "")
                if len(code) <= 32 and \
                        code in DRAFT_SOURCE_CODES:
                    source = code
                else:
                    # Missing or unknown code: the paste
                    # still parks as "other", and the
                    # fallback is counted (track CG) so a
                    # broken client is visible, not silent.
                    source = "other"
                    if body.strip():
                        _count_source_fallback(conn)
            else:
                # Main text: the browser names where it
                # came from when the box was empty and a
                # preserve paste won the field. No field
                # at all is the no-JavaScript form, whose
                # text is main-box text by instruction.
                code = request.form.get(field + "_source")
                if code is None:
                    source = "main"
                elif len(code) <= 32 and \
                        code in DRAFT_SOURCE_CODES:
                    source = code
                else:
                    source = "other"
                    if body.strip():
                        _count_source_fallback(conn)
            state, body_evicted = _park_displaced(
                conn, operator_user_id, message_id,
                park_kind, body, source=source)
            kind_states.append(state)
            evicted += body_evicted
            if index < len(extras) and state == "parked":
                extra_parked += 1
        # One kind can park several distinct texts; it
        # counts as parked if any was new, kept only when
        # every text already matched a stored version.
        if "parked" in kind_states:
            states[park_kind] = "parked"
        elif "kept" in kind_states:
            states[park_kind] = "kept"
        else:
            states[park_kind] = None
    parked = [k for k in (kind, other)
              if states[k] == "parked"]
    kept = [k for k in (kind, other)
            if states[k] == "kept"]
    displaced = "both" if len(parked) == 2 else (
        parked[0] if parked else None)
    already = "both" if len(kept) == 2 else (
        kept[0] if kept else None)
    return displaced, already, evicted, extra_parked
