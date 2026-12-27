"""Per-row assembly for the admin support thread list page
(track VE).

Extracted verbatim from support_admin_list.admin_support:
once the snapshot-pinned page query has loaded the page
rows with their replies, notes, events, thread versions,
and the operator's drafts, this step annotates the notes,
groups the drafts by message, attaches every loaded piece
to its row, and works out the next-page cursor. The view
keeps the query and the template render; this module holds
only the assembly between them. The assembly runs only
inside the admin-gated view, and the notes it attaches stay
admin-only: internal support notes are never shown or
exported to users.

Every collaborator is resolved through the
support_admin_list module object at call time (the import
at the bottom of this module; do not move it above the
function definitions), so patching a name on
support_admin_list governs this body exactly as it governed
the inline original. Patch support_admin_list for
_organize_drafts, _annotate_notes, _cursor_arg, and
MAX_THREAD_REPLIES; patch this module for the assembly
body itself. Patching this module's _assemble_rows name
does not rebind the binding support_admin_list imported;
patch support_admin_list._assemble_rows to intercept the
view (zero existing patch sites on the new name).

The moved block was previously inline and unpicklable by
path; _assemble_rows pickles under this module's path, and
no application module uses pickle at runtime.
"""


def _assemble_rows(rows, replies, notes, events, versions,
                   drafts, discarded_drafts, focus_nonce,
                   has_next):
    for note_list in notes.values():
        _support_admin_list_module._annotate_notes(note_list)
    shown_ids = {m["id"] for m in rows}
    (drafts_by_message, older_by_message, discarded_groups,
     restore_focus, orphan_drafts) = \
        _support_admin_list_module._organize_drafts(
            drafts, discarded_drafts, focus_nonce, shown_ids)
    for m in rows:
        m["replies"] = replies[m["id"]]
        m["notes"] = notes[m["id"]]
        # Superseded notes collapse behind a disclosure
        # (track BL); current and standalone notes stay
        # visible. Chain summaries stay visible either way.
        m["visible_notes"] = [n for n in m["notes"]
                              if not n["is_superseded"]]
        m["superseded_notes"] = [n for n in m["notes"]
                                 if n["is_superseded"]]
        m["chains"] = [n for n in m["notes"]
                       if n["id"] == n["chain_root"]
                       and len(n["chain_ids"]) > 1]
        m["events"] = events[m["id"]]
        m["drafts"] = drafts_by_message.get(m["id"], {})
        m["draft_older"] = older_by_message.get(m["id"], {})
        m["thread_version"] = versions[m["id"]]
        m["thread_full"] = (
            len(m["replies"])
            >= _support_admin_list_module.MAX_THREAD_REPLIES)
    next_cursor = None
    if has_next and rows:
        last = rows[-1]
        next_cursor = _support_admin_list_module._cursor_arg((
            last["handled_flag"], last["activity"], last["id"]))
    return (next_cursor, discarded_groups, restore_focus,
            orphan_drafts)


import support_admin_list as _support_admin_list_module  # noqa: E402
