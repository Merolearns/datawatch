"""Measurement event recording and contract hooks (track ID).

Extracted verbatim from events.py: the request measurement context,
the event writer, the savepoint isolation guard, and the contract
saved/run hooks. events re-exports every name here so existing
callers are unchanged. This module is the patch target for the
moved names: patch events_record.<name>, not events.<name>, because
the hooks resolve record and context here. It never imports events.
No client data belongs in this module.
"""

import contextvars
import json
import logging
from contextlib import contextmanager
from datetime import date, datetime, timezone

from events_report import now
from events_schema import (
    days_bucket,
    delivery_bucket,
    rows_bucket,
    sanitize,
    score_bucket,
    violations_bucket,
)

context = contextvars.ContextVar("measurement", default={})


def record(
    conn,
    event_type,
    properties=None,
    *,
    user_id=None,
    dataset_id=None,
    pilot_id=None,
    occurred_at=None,
    source=None,
    anon_id_hash=None,
):
    ctx = context.get()
    if dataset_id is not None and user_id is None:
        row = conn.execute(
            "SELECT user_id FROM datasets WHERE id=?", (dataset_id,)
        ).fetchone()
        user_id = row[0] if row else None
    if user_id is not None:
        row = conn.execute(
            "SELECT measurement_source FROM users WHERE id=?", (user_id,)
        ).fetchone()
        source = source or (row[0] if row else None)
        if pilot_id is None:
            row = conn.execute(
                "SELECT id FROM pilot_records WHERE user_id=?", (user_id,)
            ).fetchone()
            pilot_id = row[0] if row else None
    source = source or ctx.get("source", "organic")
    identity = anon_id_hash or ctx.get("anon_id_hash")
    if event_type == "share_link_opened":
        # The user link attributes the report to its owner, never to its viewer.
        identity = None
    return conn.execute(
        "INSERT INTO measurement_events (event_type,occurred_at,source,user_id,anon_id_hash,dataset_id,pilot_id,properties_json) VALUES (?,?,?,?,?,?,?,?)",
        (
            event_type,
            occurred_at or now(),
            source,
            user_id,
            identity,
            dataset_id,
            pilot_id,
            json.dumps(sanitize(event_type, properties or {}), sort_keys=True),
        ),
    ).lastrowid


@contextmanager
def isolated(conn):
    """Keep a measurement failure from rolling back the product write.

    On success the event still commits atomically with the product write.
    On failure only the measurement savepoint rolls back.
    """
    conn.execute("SAVEPOINT measurement_event")
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - deliberate: measurement savepoint rollback, then logged
        conn.execute("ROLLBACK TO measurement_event")
        logging.getLogger("events").warning(
            "measurement failure: %s", type(exc).__name__
        )
    finally:
        conn.execute("RELEASE measurement_event")


def result_properties(result):
    return dict(
        row_bucket=rows_bucket(result["total_rows"]),
        violation_bucket=violations_bucket(len(result.get("violations", []))),
        score_bucket=score_bucket(result["score"]),
    )


def contract_saved(conn, user_id, dataset_id, clone=False):
    row = conn.execute(
        "SELECT measurement_contract_count, measurement_first_contract_at FROM users WHERE id=?",
        (user_id,),
    ).fetchone()
    dataset = conn.execute(
        "SELECT created_at FROM datasets WHERE id=?", (dataset_id,)
    ).fetchone()
    created_at = dataset[0] if dataset else now()
    if row is None:
        count = 1
        first_created_at = created_at
    else:
        count = row[0] + 1
        first_created_at = row[1] or created_at
        conn.execute(
            "UPDATE users SET measurement_contract_count=?, measurement_first_contract_at=? WHERE id=?",
            (count, first_created_at, user_id),
        )
    ctx = context.get()
    props = dict(
        origin="clone" if clone else ctx.get("origin", "unknown"),
        template_slug=ctx.get("template_slug"),
        template_variant=ctx.get("template_variant"),
    )
    record(
        conn,
        "contract_saved",
        dict(
            props,
            is_first_contract=count == 1,
            contract_count_bucket=delivery_bucket(count),
        ),
        user_id=user_id,
        dataset_id=dataset_id,
    )
    if count == 2:
        days = (
            datetime.fromisoformat(now()).astimezone(timezone.utc).date()
            - datetime.fromisoformat(first_created_at).astimezone(timezone.utc).date()
        ).days
        record(
            conn,
            "second_contract_created",
            dict(props, days_from_first_bucket=days_bucket(days)),
            user_id=user_id,
            dataset_id=dataset_id,
        )


def contract_run(conn, dataset_id, result, source, timestamp):
    # A delivery is a client-originated run: manual upload, API ingest, or a
    # fetched file. Scheduled re-checks of the stored file emit contract_run
    # but never advance the delivery counter or repeat-3.
    mapped = {
        "manual": "manual",
        "scheduled": "scheduled",
        "api": "api",
        "fetch": "fetch",
        "url": "fetch",
        "url_fetch": "fetch",
        "scheduled_fetch": "fetch",
    }.get(source, "other")
    is_delivery = mapped in ("manual", "api", "fetch")
    days = set()
    for occurred_at, properties_json in conn.execute(
        "SELECT occurred_at, properties_json FROM measurement_events WHERE dataset_id=? AND event_type='contract_run'",
        (dataset_id,),
    ):
        if json.loads(properties_json).get("run_source") in ("manual", "api", "fetch"):
            days.add(datetime.fromisoformat(occurred_at).astimezone(timezone.utc).date())
    current = datetime.fromisoformat(timestamp).astimezone(timezone.utc).date()
    state = conn.execute(
        "SELECT measurement_repeat_3,measurement_delivery_count,measurement_last_delivery_day,measurement_first_delivery_day FROM datasets WHERE id=?",
        (dataset_id,),
    ).fetchone()
    if state is None:
        return
    increment = is_delivery and (
        current not in days and str(current) != state["measurement_last_delivery_day"]
    )
    if is_delivery:
        days.add(current)
    count = max(state["measurement_delivery_count"] + int(increment), len(days))
    known_days = days | {
        date.fromisoformat(state[key])
        for key in ("measurement_first_delivery_day", "measurement_last_delivery_day")
        if state[key]
    }
    first = min(known_days) if known_days else None
    last = max(known_days) if known_days else None
    conn.execute(
        "UPDATE datasets SET measurement_delivery_count=?,measurement_first_delivery_day=?,measurement_last_delivery_day=? WHERE id=?",
        (
            count,
            str(first) if first else None,
            str(last) if last else None,
            dataset_id,
        ),
    )
    record(
        conn,
        "contract_run",
        dict(
            result_properties(result),
            run_source=mapped,
            delivery_index_bucket=delivery_bucket(count),
        ),
        dataset_id=dataset_id,
        occurred_at=timestamp,
    )
    if is_delivery and count >= 3 and not state["measurement_repeat_3"]:
        conn.execute(
            "UPDATE datasets SET measurement_repeat_3=1 WHERE id=?", (dataset_id,)
        )
        record(
            conn,
            "contract_repeat_3",
            dict(days_from_first_bucket=days_bucket((current - first).days)),
            dataset_id=dataset_id,
            occurred_at=timestamp,
        )
