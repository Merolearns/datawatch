"""Measurement event recording and contract hooks (track ID).

Extracted verbatim from events.py: the request measurement context,
the event writer, the savepoint isolation guard, and the contract
saved/run hooks. events re-exports every name here so existing
callers are unchanged. This module is the patch target for the
moved names: patch events_record.<name>, not events.<name>, because
the hooks resolve record and context here. It never imports events.
The run hook body lives in events_contract_run (track SN) and is
re-exported below; patch events_contract_run.contract_run for that
body. The leaf resolves record, result_properties, days_bucket, and
delivery_bucket through this module at call time, so the patch seams
here still govern it.
No client data belongs in this module.
"""

import contextvars
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

from events_contract_run import contract_run  # noqa: F401  (re-exported)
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

