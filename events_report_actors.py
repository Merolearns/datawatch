"""Actor stitching for the weekly measurement report.

Extracted from events_report.py (track UW). This module is the
patch target for load_links and make_actor: patch
events_report_actors.load_links or
events_report_actors.make_actor to govern direct callers of
the leaf functions; report in events_report builds its actor
through its own re-export bindings, so a patch on
events_report.load_links or events_report.make_actor
intercepts report's stitching, while a patch on the leaf
attributes does not rebind events_report. load_links reads the
stored account linkage for anonymous ids: for each anonymous
id, the first link in time order wins. make_actor returns the
actor function report passes to the headline section and uses
in its funnel pass: an event belongs to its account when it
carries a user id or its anonymous id is linked to one, else
to its anonymous id, else to its pilot id, else to no actor.
The actor function was previously a nested function inside
report and not picklable by path; load_links and make_actor
pickle under the events_report_actors path, and the actor
function make_actor returns is a closure and does not pickle,
exactly as the nested original did not. No application module
uses pickle at runtime.
"""


def load_links(conn, end):
    # Stitch anonymous history to signup across weeks, using stored
    # account linkage. The first link in time order wins.
    links = {}
    for anon_id_hash, user_id in conn.execute(
        "SELECT anon_id_hash, user_id FROM ("
        " SELECT anon_id_hash, user_id,"
        " ROW_NUMBER() OVER (PARTITION BY anon_id_hash"
        " ORDER BY occurred_at,id) AS rn"
        " FROM measurement_events"
        " WHERE anon_id_hash IS NOT NULL AND user_id IS NOT NULL"
        " AND occurred_at < ?"
        ") WHERE rn = 1",
        (end.isoformat(),),
    ):
        links[anon_id_hash] = user_id
    return links


def make_actor(links):
    def actor(e):
        uid = e["user_id"] or links.get(e["anon_id_hash"])
        return (
            ("user", uid)
            if uid
            else (
                ("anon", e["anon_id_hash"])
                if e["anon_id_hash"]
                else (("pilot", e["pilot_id"]) if e["pilot_id"] else None)
            )
        )

    return actor
