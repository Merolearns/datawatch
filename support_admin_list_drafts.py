"""Admin support list draft grouping (track RY).

Extracted from support_admin_list.py (the grouping of the
operator parked drafts and discarded drafts for the admin
thread list page) with no behavior change: the current
draft per conversation and kind, the older versions
behind it, the discarded versions grouped per
conversation and kind, the one-time restore focus pop,
and the orphan drafts whose conversation is not on the
shown page. support_admin_list re-exports the moved name
identically; patch this module, not support_admin_list,
for the grouping body. Patching the
support_admin_list._organize_drafts attribute replaces
only the facade binding the view resolves, and patching
this module attribute does not reach the view, which
holds its own import binding. The restore focus pop is
bound from support_draft_focus, its canonical home, the
identical object support_routes re-exports. The moved
function pickles under this module path; old pickles
resolve through the re-export. No application module
uses pickle at runtime (tests only, in-process), so no
function pickles persist across a deploy.
"""

from support_draft_focus import _pop_restore_focus


def _organize_drafts(drafts, discarded_drafts, focus_nonce,
                     shown_ids):
    """Group the admin list page draft state.

    Returns (drafts_by_message, older_by_message,
    discarded_groups, restore_focus, orphan_drafts): the
    first draft per conversation and kind is current and
    later ones are its older versions; discarded drafts
    group per conversation and kind in first-seen order;
    the restore focus flash is popped against the grouped
    current drafts; orphan drafts are copies of current
    drafts for conversations outside shown_ids, each
    carrying its older versions, with the grouped drafts
    left unmutated.
    """
    drafts_by_message = {}
    older_by_message = {}
    for d in drafts:
        kinds = drafts_by_message.setdefault(d["message_id"], {})
        if d["kind"] in kinds:
            older_by_message.setdefault(
                d["message_id"], {}).setdefault(
                    d["kind"], []).append(d)
        else:
            kinds[d["kind"]] = d
    # Group discarded drafts per conversation and kind
    # (track BW): one undo form and one preserve-text
    # disclosure serve every version in the group, so each
    # discarded version no longer adds a summary tab stop.
    discarded_groups = []
    groups_by_key = {}
    for d in discarded_drafts:
        key = (d["message_id"], d["kind"])
        group = groups_by_key.get(key)
        if group is None:
            group = {"message_id": d["message_id"],
                     "kind": d["kind"],
                     "subject": d.get("subject") or "",
                     "drafts": []}
            groups_by_key[key] = group
            discarded_groups.append(group)
        group["drafts"].append(d)
    restore_focus = _pop_restore_focus(
        focus_nonce,
        drafts_by_message)
    orphan_drafts = []
    for mid, kinds in drafts_by_message.items():
        if mid in shown_ids:
            continue
        for kind, d in kinds.items():
            d = dict(d)
            d["older"] = older_by_message.get(mid, {}).get(
                kind, [])
            orphan_drafts.append(d)
    return (drafts_by_message, older_by_message,
            discarded_groups, restore_focus, orphan_drafts)
