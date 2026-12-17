"""Measurement account lifecycle: export, anonymize, prune, source.

Extracted from events.py (track HV). Patch this module, not events,
for the moved names; events re-exports them identically.
"""

import json

from events_report import retention_cutoff
from events_schema import SOURCES


def anonymize_account(conn, user_id):
    hashes = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT anon_id_hash FROM measurement_events WHERE user_id=? AND anon_id_hash IS NOT NULL",
            (user_id,),
        )
    ]
    for h in hashes:
        conn.execute(
            "UPDATE measurement_events SET user_id=NULL,dataset_id=NULL,anon_id_hash=NULL,pilot_id=NULL WHERE anon_id_hash=? AND (user_id IS NULL OR user_id=?)",
            (h, user_id),
        )
    conn.execute(
        "UPDATE measurement_events SET user_id=NULL,dataset_id=NULL,anon_id_hash=NULL,pilot_id=NULL WHERE user_id=? OR pilot_id IN (SELECT id FROM pilot_records WHERE user_id=?)",
        (user_id, user_id),
    )
    conn.execute(
        "UPDATE pilot_records SET user_id=NULL,label='Deleted account',note=NULL,hand_fixes_remaining=NULL WHERE user_id=?",
        (user_id,),
    )


def export(conn, user_id, limit=10_000, offset=0, since=None,
           until=None):
    """Newest `limit` events for the account, oldest first, plus the
    exact total so a capped export can say it is truncated. Offset
    pages through older events in the same stable id order; since
    and until bound occurred_at (inclusive) and the total counts
    only the range."""
    where = (
        "(user_id=? OR (user_id IS NULL AND anon_id_hash IN"
        " (SELECT anon_id_hash FROM measurement_events"
        " WHERE user_id=? AND anon_id_hash IS NOT NULL)))"
    )
    params = [user_id, user_id]
    if since:
        where += " AND occurred_at >= ?"
        params.append(since)
    if until:
        where += " AND occurred_at <= ?"
        params.append(until)
    total = conn.execute(
        f"SELECT COUNT(*) FROM measurement_events WHERE {where}",
        params,
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT event_type,occurred_at,source,dataset_id,properties_json"
        f" FROM measurement_events WHERE {where}"
        " ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    result = []
    for r in reversed(rows):
        item = dict(r)
        item["properties"] = json.loads(item.pop("properties_json"))
        result.append(item)
    pilot = conn.execute(
        "SELECT * FROM pilot_records WHERE user_id=?", (user_id,)
    ).fetchone()
    return result, dict(pilot) if pilot else None, total


def prune(conn, timestamp=None):
    return conn.execute(
        "DELETE FROM measurement_events WHERE julianday(occurred_at) < julianday(?)",
        (retention_cutoff(timestamp).isoformat(),),
    ).rowcount


def set_source(conn, user_id, source, backfill=False):
    if source not in SOURCES:
        raise ValueError("Invalid source")
    if not conn.execute(
        "UPDATE users SET measurement_source=? WHERE id=?", (source, user_id)
    ).rowcount:
        raise ValueError("User not found")
    if backfill:
        conn.execute(
            "UPDATE measurement_events SET source=? WHERE user_id=? OR (user_id IS NULL AND anon_id_hash IN (SELECT anon_id_hash FROM measurement_events WHERE user_id=? AND anon_id_hash IS NOT NULL))",
            (source, user_id, user_id),
        )
