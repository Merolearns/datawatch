"""Support operator notes and reset history (track EQ).

Extracted verbatim from support_routes.py: operator-note
grouping and correction-chain annotation, plus the source
fallback reset history helpers. support_routes re-exports
every moved name so existing callers are unchanged.
"""

import json

from flask import session

import store

MAX_THREAD_NOTES = 100
RESET_HISTORY_PAGE_SIZE = 25


def _notes(conn, message_ids):
    """Operator notes grouped by message id, oldest first."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, author, body, created_at,"
        " corrects_note_id"
        " FROM support_notes WHERE message_id IN (%s)"
        " ORDER BY id" % marks,
        tuple(message_ids),
    ):
        grouped[row["message_id"]].append(dict(row))
    return grouped


def _annotate_notes(notes):
    """Correction chains with a current-truth pointer (BK).

    Notes linked by corrects_note_id form a tree rooted at
    the original note. A note nobody corrected is the
    current version of its branch; a corrected note is
    superseded. Branching corrections each keep their own
    current note, because two corrections of one note may
    fix different errors and neither silently replaces the
    other. Standalone notes get no label. Mutates the note
    dicts in place.
    """
    by_id = {n["id"]: n for n in notes}

    def root_of(note):
        seen = set()
        cur = note
        while cur["corrects_note_id"] in by_id \
                and cur["id"] not in seen:
            seen.add(cur["id"])
            cur = by_id[cur["corrects_note_id"]]
        return cur["id"]

    trees = {}
    for n in notes:
        n["corrected_by"] = []
        trees.setdefault(root_of(n), []).append(n)
    for n in notes:
        target = by_id.get(n["corrects_note_id"])
        if target is not None:
            target["corrected_by"].append(n["id"])
    for root_id, tree in trees.items():
        chain = sorted(n["id"] for n in tree)
        current_ids = [n["id"] for n in tree
                       if not n["corrected_by"]] \
            if len(chain) > 1 else []
        latest = max(tree, key=lambda n: n["id"])
        for n in tree:
            n["chain_latest_author"] = latest["author"]
            n["chain_latest_at"] = latest["created_at"]
            n["chain_root"] = root_id
            n["chain_ids"] = chain
            n["chain_current_ids"] = current_ids
            n["is_current"] = n["id"] in current_ids
            n["is_superseded"] = bool(n["corrected_by"])


def _admin_timezone(conn):
    """The signed-in admin's timezone name, or None (CO).

    Reset times stay stated in UTC; when the admin has
    set a timezone on their account, the local time is
    shown beside it so the history reads in their day.
    """
    row = conn.execute(
        "SELECT timezone FROM users WHERE id = ?",
        (session.get("user_id"),)).fetchone()
    name = row[0] if row else None
    return name if store.valid_timezone_name(name or "") \
        else None


def _reset_entry(created_at, metadata_json, username,
                 tz_name=None):
    """One fallback reset for display, aggregate only."""
    try:
        previous_total = json.loads(
            metadata_json or "{}").get("previous_total")
    except ValueError:
        previous_total = None
    if not isinstance(previous_total, int) or \
            isinstance(previous_total, bool):
        previous_total = None
    return {
        "at": (created_at or "")[:16].replace("T", " "),
        "at_local": store.format_timestamp_in_timezone(
            created_at, tz_name),
        "tz_name": tz_name if tz_name else "",
        "previous_total": previous_total,
        "actor": username or "a former admin",
    }


def _source_fallback_stats(conn, tz_name=None):
    row = conn.execute(
        "SELECT total, last_at FROM"
        " support_source_fallback_counter WHERE id=1"
    ).fetchone()
    total, last = (0, "") if row is None else (
        row[0], (row[1] or "")[:16].replace("T", " "))
    # Reset history (tracks CH/CM): a fresh count means
    # little without knowing when the baseline was
    # cleared and what it held, so recent audit entries
    # are read back for display, newest first. The
    # history shows even at a zero count, or a reset
    # would erase its own context. Aggregate only: time,
    # cleared count, and who reset it, never any text or
    # submitted code (none is stored).
    history = []
    for created_at, metadata_json, username in conn.execute(
            "SELECT a.created_at, a.metadata_json,"
            " u.username FROM audit_log a"
            " LEFT JOIN users u ON u.id = a.actor_user_id"
            " WHERE a.event_type ="
            " 'support_source_fallback_reset'"
            " ORDER BY a.id DESC LIMIT 5"):
        history.append(_reset_entry(
            created_at, metadata_json, username, tz_name))
    last_reset = history[0]["at"] if history else ""
    last_reset_total = (
        history[0]["previous_total"] if history else None)
    return total, last, last_reset, last_reset_total, history
