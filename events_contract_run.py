"""Measurement contract run hook and delivery counting (track SN).

Extracted verbatim from events_record: the contract_run hook, which
maps a run source to its delivery kind, counts distinct delivery days
per dataset, maintains the first/last delivery day and the repeat-3
flag on the dataset row, and records the contract_run (and, at the
third delivery, contract_repeat_3) events with bucketed properties
only. events_record re-exports contract_run so existing callers are
unchanged. This module is the patch target for the run hook body:
patch events_contract_run.contract_run for the body. Patching the
events_contract_run.contract_run attribute does not rebind
events_record.contract_run or events.contract_run, which keep their
own import bindings (pinned in the track SN tests).

Every collaborator the body reads from the old module namespace
(record, result_properties, days_bucket, delivery_bucket) resolves
through the events_record module object at call time, so patching
any of those names on events_record governs the hook exactly as
before the split. The remaining names the body reads (json, date,
datetime, timezone) are standard library modules and classes, bound
identically here. The events_record import is function-local so the
import order between the two modules never matters: events_record
imports contract_run from this module, and this module only touches
events_record when the hook is called.

Pickle note: contract_run pickles under the events_contract_run
path, which did not exist before the split; old-path pickles naming
events_record.contract_run still resolve through the re-export
(pinned). New-path pickles would not unpickle on a pre-split
rollback build; no persisted function pickles are known in the app.

No client data belongs in this module: properties carry buckets,
never file names, cell values, or emails.
"""

import json
from datetime import date, datetime, timezone


def contract_run(conn, dataset_id, result, source, timestamp):
    import events_record as _record_module  # call-time seam, see docstring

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
    _record_module.record(
        conn,
        "contract_run",
        dict(
            _record_module.result_properties(result),
            run_source=mapped,
            delivery_index_bucket=_record_module.delivery_bucket(count),
        ),
        dataset_id=dataset_id,
        occurred_at=timestamp,
    )
    if is_delivery and count >= 3 and not state["measurement_repeat_3"]:
        conn.execute(
            "UPDATE datasets SET measurement_repeat_3=1 WHERE id=?", (dataset_id,)
        )
        _record_module.record(
            conn,
            "contract_repeat_3",
            dict(
                days_from_first_bucket=_record_module.days_bucket(
                    (current - first).days
                )
            ),
            dataset_id=dataset_id,
            occurred_at=timestamp,
        )
