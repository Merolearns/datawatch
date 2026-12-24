"""Support draft restore-focus flash (track QJ).

Extracted verbatim from support_draft_display.py (the
one-time focus target set by a restore POST and consumed
by the next admin page render) with no behavior change.
support_draft_display.py re-exports both moved names so
existing callers are unchanged, and this module is the
patch target for the moved names. The UTC clock helper
is defined here the same way as in
support_draft_display (both call timeutil.utc_now). The
moved functions pickle under this module path; old
pickles resolve through the re-export. No application
module uses pickle at runtime (tests only, in-process),
so no function pickles persist across a deploy.
"""

import datetime
import hmac
import secrets

from flask import session

import timeutil

from support_draft_preview import _draft_label_preview


def _now():
    return timeutil.utc_now()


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
