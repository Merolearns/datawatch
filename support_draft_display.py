"""Support draft display and listing helpers (track HI).

Extracted verbatim from support_drafts.py (draft previews,
restore-button labels, the restore-focus flash, draft
annotation, and the live/discarded draft listings) with no
behavior change. support_drafts.py re-exports every moved
name so existing callers are unchanged. The UTC clock
helper and the display constants moved with the slice
because the listings read them; support_drafts re-exports
those too, and this module is the patch target for the
moved names. Draft preview and restore-label text moved
to support_draft_preview.py in track OA and are
re-exported here; patch that module for those names.
"""

import datetime
import hmac
import secrets

from flask import request, session

import timeutil

# Draft preview and restore-label text lives in
# support_draft_preview.py (track OA); re-exported here
# so every existing caller is unchanged. Patch
# support_draft_preview for the moved names.
from support_draft_preview import (  # noqa: F401
    DRAFT_LABEL_PREVIEW_CHARS,
    DRAFT_PREVIEW_CHARS,
    DRAFT_PREVIEW_LINES,
    _draft_label_preview,
    _draft_label_time,
    _draft_preview,
)

def _now():
    return timeutil.utc_now()

DRAFT_MAX_AGE_DAYS = 7
# A discarded version stays recoverable this long (track
# BM), then it is deleted for good.
DRAFT_UNDO_MINUTES = 10


# Where a rescued extra paste came from (track CD): the
# browser names the section, the server only accepts
# these codes and renders its own wording, so a crafted
# form cannot put arbitrary text in the version list.
DRAFT_SOURCES = {
    # Main-box text parked on restore, undo, or the
    # stale-thread go-back (track CG). The kind is named
    # at render time; see _annotate_draft.
    "main": "Parked from the main box.",
    "discarded": "Rescued from the discarded versions"
                 " section.",
    "older": "Rescued from the older versions section.",
    "preserve": "Rescued from the keep-text box in"
                " this section.",
    "other": "Rescued from another part of this page.",
    # A rescued paste identical to a stored version
    # creates no duplicate; the label says the text was
    # also found there, not that the version came from
    # there (track CD review).
    "also-discarded": "Also found in the discarded"
                      " versions section; no duplicate"
                      " was created.",
    "also-older": "Also found in the older versions"
                  " section; no duplicate was created.",
    "also-preserve": "Also found in the keep-text box"
                     " in this section; no duplicate"
                     " was created.",
    "also-other": "Also found in another part of this"
                  " page; no duplicate was created.",
}


def _form_draft_id():
    raw = request.form.get("draft_id", "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None








def _flash_restore_focus(message_id, kind, draft_id, body):
    """One-time focus target after a restore (track DK).

    The restore reload used to drop keyboard focus at the
    page top, far from the box that changed. The flash
    lives in the signed session and is popped by the next
    admin page render, so an ordinary load or a crafted
    link can never steal focus: only the operator own
    restore POST sets it, and a refresh does not repeat
    it. The preview names the version for the status
    announcement beside the restored box.
    """
    nonce = secrets.token_urlsafe(16)
    session["support_restore_focus"] = {
        "message_id": message_id,
        "kind": kind,
        "draft_id": draft_id,
        "preview": _draft_label_preview(body),
        "nonce": nonce,
        "at": _now().isoformat(),
    }
    return nonce


def _pop_restore_focus(nonce, drafts_by_message):
    """Consume the restore flash only on its own load.

    The redirect carries a single-use nonce, so another
    tab refreshing the admin page cannot consume the
    flash or steal focus mid-typing. The flash must be
    recent and its draft must still be the current
    version for that conversation and kind; a version
    since sent, discarded, or replaced earns no false
    restored announcement (track DK review).
    """
    flash = session.get("support_restore_focus")
    if not isinstance(flash, dict):
        return None
    try:
        age = (_now() - datetime.datetime.fromisoformat(
            str(flash.get("at")))).total_seconds()
    except (TypeError, ValueError):
        age = None
    if age is None or age < 0 or age > 120:
        session.pop("support_restore_focus", None)
        return None
    if not nonce or not hmac.compare_digest(
            str(flash.get("nonce") or ""), nonce):
        return None
    session.pop("support_restore_focus", None)
    if flash.get("kind") not in ("reply", "note"):
        return None
    if not isinstance(flash.get("message_id"), int):
        return None
    if not isinstance(flash.get("draft_id"), int):
        return None
    if not isinstance(flash.get("preview"), str):
        return None
    current = drafts_by_message.get(
        flash["message_id"], {}).get(flash["kind"])
    if current is None or \
            current["id"] != flash["draft_id"]:
        return None
    return flash


def _annotate_draft(d):
    try:
        parked = datetime.datetime.fromisoformat(
            d["created_at"])
        d["expires"] = (parked + datetime.timedelta(
            days=DRAFT_MAX_AGE_DAYS)).date().isoformat()
    except ValueError:
        d["expires"] = ""
    d["preview"], d["preview_truncated"] = _draft_preview(
        d["body"])
    d["label_preview"] = _draft_label_preview(d["body"])
    d["label_time"] = _draft_label_time(d["created_at"])
    if d.get("source") == "main":
        d["source_label"] = (
            "Parked from the main " + d.get("kind", "")
            + " box.")
    elif d.get("source"):
        d["source_label"] = DRAFT_SOURCES.get(
            d["source"], "")
    else:
        # Legacy versions predate source labels (track
        # CG): say the source was not recorded instead
        # of implying one.
        d["source_label"] = (
            "Source not recorded: parked before source"
            " labels existed.")
    return d


def _operator_drafts(conn, operator_user_id):
    """Live draft versions, newest first per thread and kind.

    Expired versions are dropped. The first entry for each
    (message, kind) is the version restored into the form;
    the rest are older versions the operator can pick.
    Discarded versions are not live and never listed here.
    """
    cutoff = (_now() - datetime.timedelta(
        days=DRAFT_MAX_AGE_DAYS)).isoformat()
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE created_at < ? AND discarded_at IS NULL",
        (cutoff,))
    drafts = [dict(r) for r in conn.execute(
        "SELECT d.id, d.message_id, d.kind, d.body, d.final,"
        " d.corrects_note_id, d.created_at, d.source,"
        " COALESCE(m.subject, '') AS subject"
        " FROM support_drafts d"
        " LEFT JOIN support_messages m"
        " ON m.id = d.message_id"
        " WHERE d.operator_user_id=?"
        " AND d.discarded_at IS NULL"
        " ORDER BY d.message_id, d.kind,"
        " d.created_at DESC, d.id DESC",
        (operator_user_id,))]
    return [_annotate_draft(d) for d in drafts]


def _discarded_drafts(conn, operator_user_id):
    """Discarded versions still inside the undo window.

    Older ones are purged for good. Newest discard first.
    """
    cutoff = (_now() - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE discarded_at IS NOT NULL AND discarded_at < ?",
        (cutoff,))
    drafts = [dict(r) for r in conn.execute(
        "SELECT d.id, d.message_id, d.kind, d.body, d.final,"
        " d.corrects_note_id, d.created_at, d.discarded_at,"
        " d.source, m.subject AS subject"
        " FROM support_drafts d"
        " JOIN support_messages m ON m.id = d.message_id"
        " WHERE d.operator_user_id=?"
        " AND d.discarded_at IS NOT NULL"
        " ORDER BY d.discarded_at DESC, d.id DESC",
        (operator_user_id,))]
    for d in drafts:
        _annotate_draft(d)
        try:
            gone = datetime.datetime.fromisoformat(
                d["discarded_at"]) + datetime.timedelta(
                    minutes=DRAFT_UNDO_MINUTES)
            d["undo_until"] = gone.strftime("%H:%M UTC")
            remaining = gone - _now()
            minutes = int(remaining.total_seconds() // 60)
            if remaining.total_seconds() > 0 and minutes < 1:
                d["undo_remaining"] = "less than a minute"
            elif minutes == 1:
                d["undo_remaining"] = "about 1 minute"
            else:
                d["undo_remaining"] = (
                    f"about {max(minutes, 0)} minutes")
        except ValueError:
            d["undo_until"] = ""
            d["undo_remaining"] = ""
    return drafts
