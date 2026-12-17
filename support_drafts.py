"""Support draft parking and restore (track EO).

Extracted verbatim from support_routes.py (draft versions,
discard/undo, displaced-text parking, carry rescue, restore
focus flash, draft previews and listings) with no behavior
change. support_routes.py re-exports every moved name so
existing callers are unchanged; routes stay in
support_routes.py. The secret-redaction patterns and the UTC
clock helper moved with the slice because draft parking
redacts before storage; support_routes re-exports those too.
purge_expired_drafts stays in support_routes.py because it
opens the support schema connection.
"""

import datetime
import hmac
import re
import secrets

from flask import request, session

import timeutil

MAX_BODY = 4000


_SECRET_PATTERNS = (
    # Share links are bearer credentials; API keys and tokens too.
    re.compile(r"/share/[A-Za-z0-9_-]{16,}(?:[?#][^\s]*)?"),
    re.compile(r"\b(?:sk|api|key|token)[-_][A-Za-z0-9_-]{12,}\b", re.I),
    re.compile(r"\b[A-Za-z0-9_-]{40,}\b"),
)

def redact_secrets(text):
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def _now():
    return timeutil.utc_now()

DRAFT_MAX_AGE_DAYS = 7
# Versions kept per operator, thread, and kind (track BL):
# enough for a few tabs, bounded so parking cannot grow the
# table without limit. Oldest versions drop first.
DRAFT_VERSION_CAP = 5
# A discarded version stays recoverable this long (track
# BM), then it is deleted for good.
DRAFT_UNDO_MINUTES = 10
# Discarded versions kept per operator, thread, and kind
# inside the undo window; older discards purge first, so
# park/discard cycles cannot accumulate without limit.
DRAFT_DISCARDED_CAP = 5
# Older versions list a short preview, not the full body,
# so five versions cannot make the admin page endless.
DRAFT_PREVIEW_CHARS = 200
DRAFT_PREVIEW_LINES = 2
# Accessible-name preview for restore buttons (track DE):
# first words only, so the name stays short enough to
# hear while still telling same-minute versions apart.
DRAFT_LABEL_PREVIEW_CHARS = 60


def _next_draft_stamp(conn, operator_user_id, message_id, kind):
    """Timestamp strictly newer than the group's newest.

    Ordering is created_at then id, so an undo of an old
    row landing in the same instant as a fresh park could
    lose the tie to the newer id and not be the restored
    version. A monotonic stamp makes the last action the
    newest, deterministically.
    """
    now = _now()
    row = conn.execute(
        "SELECT MAX(created_at) FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?",
        (operator_user_id, message_id, kind),
    ).fetchone()
    if row and row[0]:
        try:
            latest = datetime.datetime.fromisoformat(row[0])
        except ValueError:
            latest = None
        if latest is not None and latest >= now:
            now = latest + datetime.timedelta(microseconds=1)
    return now.isoformat()


def _cap_discarded(conn, operator_user_id, message_id, kind):
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NOT NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NOT NULL"
        "  ORDER BY discarded_at DESC, id DESC LIMIT ?)",
        (operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_DISCARDED_CAP),
    )


def _save_draft(conn, operator_user_id, message_id, kind, body,
                final=False, corrects_note_id=None, source=None):
    """Park one draft version atomically (tracks BL, BM).

    Parking text that differs from the newest live version
    keeps both, so two tabs no longer overwrite each other.
    Re-parking identical text only refreshes its timestamp.
    Versions past the cap drop oldest first. The compare,
    insert, and cap eviction run in one BEGIN IMMEDIATE
    transaction, so simultaneous parks from two tabs cannot
    both pass the compare (duplicating identical text) or
    both insert past the cap. Returns how many oldest
    versions the cap evicted, so the caller can say so.
    The caller still commits.
    """
    body = redact_secrets(body)
    final_flag = 1 if final else 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE discarded_at IS NOT NULL AND discarded_at < ?",
        ((_now() - datetime.timedelta(
            minutes=DRAFT_UNDO_MINUTES)).isoformat(),))
    newest = conn.execute(
        "SELECT id, body, final, corrects_note_id, source"
        " FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (operator_user_id, message_id, kind),
    ).fetchone()
    if newest is not None and newest["body"] == body \
            and newest["final"] == final_flag \
            and newest["corrects_note_id"] == corrects_note_id:
        # A rescued copy of the newest text still records
        # where it was rescued from, once (track CD). A
        # main-box re-park never relabels a legacy version
        # that has no recorded source (track CG): its
        # origin stays honestly unrecorded.
        conn.execute(
            "UPDATE support_drafts SET created_at=?,"
            " source=COALESCE(source, ?) WHERE id=?",
            (_next_draft_stamp(conn, operator_user_id,
                               message_id, kind),
             None if source == "main" else source,
             newest["id"]))
        return 0
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body, final,"
        " corrects_note_id, created_at, source)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (operator_user_id, message_id, kind, body, final_flag,
         corrects_note_id,
         _next_draft_stamp(conn, operator_user_id,
                           message_id, kind), source),
    )
    # Evicted versions are not deleted outright: they move
    # to the discarded state, so the operator can undo the
    # eviction inside the same window as a discard.
    cur = conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL"
        "  ORDER BY created_at DESC, id DESC LIMIT ?)",
        (_now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _cap_discarded(conn, operator_user_id, message_id, kind)
    return evicted


def _discard_draft(conn, operator_user_id, message_id, kind,
                   draft_id=None):
    """Discard one live version, recoverably (track BM).

    The row is marked discarded instead of deleted, so the
    operator can undo from the admin page for
    DRAFT_UNDO_MINUTES; after that it is purged. Discard
    names its version; a pre-versioning form names only the
    thread and kind, so the newest live version goes.
    Returns True when a version was discarded.
    """
    if draft_id is not None:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?"
            " AND discarded_at IS NULL",
            (_now().isoformat(), draft_id, operator_user_id,
             message_id, kind),
        )
    else:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id = (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (_now().isoformat(), operator_user_id,
             message_id, kind),
        )
    if cur.rowcount == 1:
        _cap_discarded(conn, operator_user_id, message_id, kind)
        return True
    return False


def _undiscard_draft(conn, operator_user_id, message_id, kind,
                     draft_id):
    """Undo a discard inside the window (track BM).

    The version comes back live with a refreshed timestamp,
    so it is the one restored into the form and its expiry
    restarts. The cap still holds: versions past it drop
    oldest first. Returns (restored, evicted, expired); a
    version past the undo window is deleted and reported
    expired, so the operator hears which happened.
    """
    if draft_id is None:
        return False, 0, False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT discarded_at FROM support_drafts"
        " WHERE id=? AND operator_user_id=?"
        " AND message_id=? AND kind=?"
        " AND discarded_at IS NOT NULL",
        (draft_id, operator_user_id, message_id, kind),
    ).fetchone()
    if row is None:
        return False, 0, False
    cutoff = (_now() - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    if row["discarded_at"] < cutoff:
        conn.execute(
            "DELETE FROM support_drafts WHERE id=?", (draft_id,))
        return False, 0, True
    cur = conn.execute(
        "UPDATE support_drafts"
        " SET discarded_at=NULL, created_at=?"
        " WHERE id=? AND discarded_at IS NOT NULL"
        " AND discarded_at >= ?",
        (_next_draft_stamp(conn, operator_user_id,
                           message_id, kind), draft_id, cutoff),
    )
    if cur.rowcount != 1:
        return False, 0, True
    # Evicted versions are not deleted outright: they move
    # to the discarded state, so the operator can undo the
    # eviction inside the same window as a discard.
    cur = conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL"
        "  ORDER BY created_at DESC, id DESC LIMIT ?)",
        (_now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _cap_discarded(conn, operator_user_id, message_id, kind)
    return True, evicted, False


def _clear_draft(conn, operator_user_id, message_id, kind,
                 draft_id=None, posted_body=None):
    """Clear one draft version (track BL).

    Posting clears only the version that was restored into
    the form, never a newer version parked from another tab
    meanwhile. A form rendered before versioning carries no
    draft id; it clears a version only when its body matches
    what was posted, so an unseen parked version survives.
    Discarded versions waiting out their undo window are
    never touched here; explicit discard is _discard_draft.
    """
    if draft_id is not None:
        conn.execute(
            "DELETE FROM support_drafts"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?"
            " AND discarded_at IS NULL",
            (draft_id, operator_user_id, message_id, kind),
        )
        return
    if posted_body is None:
        # No draft id and no posted body: the newest live
        # version goes.
        conn.execute(
            "DELETE FROM support_drafts WHERE id ="
            " (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (operator_user_id, message_id, kind),
        )
        return
    conn.execute(
        "DELETE FROM support_drafts WHERE id ="
        " (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL AND body=?"
        "  ORDER BY created_at DESC, id DESC LIMIT 1)",
        (operator_user_id, message_id, kind,
         redact_secrets(posted_body)),
    )


def _draft_versions_left(conn, operator_user_id, message_id,
                         kind):
    return conn.execute(
        "SELECT COUNT(*) FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL",
        (operator_user_id, message_id, kind),
    ).fetchone()[0]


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

def _form_draft_id():
    raw = request.form.get("draft_id", "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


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
