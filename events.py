"""Private first-party measurement. No client data belongs in this module."""

import argparse
import contextvars
import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone

import dbconn

context = contextvars.ContextVar("measurement", default={})

from events_schema import (  # noqa: F401  (re-exported)
    BUCKETS,
    ENUMS,
    SCHEMA,
    SOURCES,
    STAGES,
    amount_bucket,
    anon_hash,
    bucket,
    columns_bucket,
    days_bucket,
    delivery_bucket,
    rows_bucket,
    sanitize,
    score_bucket,
    slug,
    violations_bucket,
)

from events_report import (  # noqa: F401  (re-exported)
    FUNNEL,
    now,
    report,
    retention_cutoff,
    week_start,
)

def connect(path):
    return dbconn.connect(path)


def init_schema(conn):
    columns = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    for name, ddl in [
        ("measurement_source", "TEXT NOT NULL DEFAULT 'organic'"),
        ("is_admin", "INTEGER NOT NULL DEFAULT 0"),
        ("measurement_contract_count", "INTEGER NOT NULL DEFAULT 0"),
        ("measurement_first_contract_at", "TEXT"),
    ]:
        if name not in columns:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
    dataset_columns = {r[1] for r in conn.execute("PRAGMA table_info(datasets)")}
    for name, ddl in (
        ("measurement_repeat_3", "INTEGER NOT NULL DEFAULT 0"),
        ("measurement_delivery_count", "INTEGER NOT NULL DEFAULT 0"),
        ("measurement_last_delivery_day", "TEXT"),
        ("measurement_first_delivery_day", "TEXT"),
    ):
        if name not in dataset_columns:
            conn.execute(f"ALTER TABLE datasets ADD COLUMN {name} {ddl}")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS measurement_events (
          id INTEGER PRIMARY KEY, event_type TEXT NOT NULL, occurred_at TEXT NOT NULL,
          source TEXT NOT NULL, user_id INTEGER, anon_id_hash TEXT, dataset_id INTEGER,
          pilot_id INTEGER, properties_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS pilot_records (
          id INTEGER PRIMARY KEY, user_id INTEGER UNIQUE, label TEXT NOT NULL, stage TEXT NOT NULL,
          stated_price_cents INTEGER, price_response TEXT, paid_amount_cents INTEGER,
          paid_started_at TEXT, hand_fixes_remaining TEXT, note TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS measurement_weekly_aggregates (
          week_start TEXT, source TEXT, metric TEXT, value INTEGER, generated_at TEXT,
          PRIMARY KEY (week_start, source, metric));
        CREATE TABLE IF NOT EXISTS measurement_weekly_decisions (
          week_start TEXT PRIMARY KEY, decision TEXT NOT NULL, updated_at TEXT NOT NULL);
    """)
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "datasets" in tables:
        # Legacy accounts and contracts predate measurement. Backfill lifetime
        # counters only where measurement has not recorded activity yet, so
        # retention pruning can never lower a counter that is already live.
        conn.execute(
            """
            UPDATE users SET
              measurement_contract_count = (
                SELECT count(*) FROM datasets WHERE datasets.user_id = users.id
              ),
              measurement_first_contract_at = COALESCE(
                measurement_first_contract_at,
                (SELECT min(created_at) FROM datasets WHERE datasets.user_id = users.id)
              )
            WHERE measurement_contract_count = 0
              AND EXISTS (SELECT 1 FROM datasets WHERE datasets.user_id = users.id)
            """
        )
        if "runs" in tables:
            run_columns = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
            delivery_filter = (
                "AND runs.source IN ('manual', 'api', 'url', 'fetch', 'url_fetch', 'scheduled_fetch')"
                if "source" in run_columns
                else ""
            )
            delivery_days = {}
            for dataset_id, created_at in conn.execute(
                f"""
                SELECT datasets.id, runs.created_at
                FROM datasets JOIN runs ON runs.dataset_id = datasets.id
                WHERE datasets.measurement_delivery_count = 0 {delivery_filter}
                """
            ):
                try:
                    day = datetime.fromisoformat(created_at).astimezone(timezone.utc).date()
                except (TypeError, ValueError):
                    continue
                delivery_days.setdefault(dataset_id, set()).add(day)
            for dataset_id, days in delivery_days.items():
                conn.execute(
                    """
                    UPDATE datasets SET measurement_delivery_count = ?,
                      measurement_first_delivery_day = ?,
                      measurement_last_delivery_day = ?,
                      measurement_repeat_3 = ?
                    WHERE id = ? AND measurement_delivery_count = 0
                    """,
                    (len(days), str(min(days)), str(max(days)), int(len(days) >= 3), dataset_id),
                )
    for name, cols in [
        ("time_type", "occurred_at,event_type"),
        ("user_time", "user_id,occurred_at"),
        ("anon_time", "anon_id_hash,occurred_at"),
        ("dataset_time", "dataset_id,occurred_at"),
        ("pilot_time", "pilot_id,occurred_at"),
        # Weekly report: bounded window scans, stage history by type,
        # and pilot delivery history by account or pilot.
        ("type_time", "event_type,occurred_at"),
        ("user_type_time", "user_id,event_type,occurred_at"),
        ("pilot_type_time", "pilot_id,event_type,occurred_at"),
    ]:
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS measurement_{name} ON measurement_events ({cols})"
        )
    # Anonymous-to-account stitching reads only linked pairs.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS measurement_link"
        " ON measurement_events (anon_id_hash,occurred_at,id,user_id)"
        " WHERE anon_id_hash IS NOT NULL AND user_id IS NOT NULL"
    )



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
        logging.getLogger(__name__).warning(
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


def pilot_upsert(conn, *, label, user_id=None, pilot_id=None, **values):
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 120:
        raise ValueError("Label must contain 1 to 120 characters")
    if "stated_price_cents" in values and "price_response" not in values:
        values["price_response"] = "stated"
    allowed = {
        "stage",
        "stated_price_cents",
        "price_response",
        "paid_amount_cents",
        "hand_fixes_remaining",
        "note",
    }
    if values.keys() - allowed:
        raise ValueError("Unknown pilot field")
    for k, v in values.items():
        if k.endswith("_cents") and (type(v) is not int or not 0 <= v <= 100_000_000):
            raise ValueError("Amounts must be integer cents from 0 to 100000000")
        if k in ("note", "hand_fixes_remaining") and (
            not isinstance(v, str) or len(v) > 2000
        ):
            raise ValueError("Pilot text must be at most 2000 characters")
    if values.get("stage", "recruited") not in STAGES or values.get(
        "price_response", "maybe"
    ) not in ("stated", "no", "maybe"):
        raise ValueError("Invalid pilot stage or price response")
    if (
        user_id is not None
        and not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone()
    ):
        raise ValueError("User not found")
    if pilot_id is not None:
        if type(pilot_id) is not int or pilot_id <= 0:
            raise ValueError("Pilot not found")
        old_row = conn.execute(
            "SELECT * FROM pilot_records WHERE id=?", (pilot_id,)
        ).fetchone()
        if old_row is None:
            raise ValueError("Pilot not found")
        if (
            user_id is not None
            and old_row["user_id"] is not None
            and old_row["user_id"] != user_id
        ):
            raise ValueError("Pilot record belongs to another account")
    else:
        old_row = (
            conn.execute(
                "SELECT * FROM pilot_records WHERE user_id=?", (user_id,)
            ).fetchone()
            if user_id is not None
            else None
        )
    if pilot_id is None and user_id is None:
        matches = conn.execute(
            "SELECT * FROM pilot_records WHERE user_id IS NULL AND label=?",
            (label.strip(),),
        ).fetchall()
        if len(matches) > 1:
            raise ValueError("Ambiguous pilot label; use a unique label")
        old_row = matches[0] if matches else None
    old = dict(old_row) if old_row else {}
    merged = dict(old, **values)
    if (
        merged.get("price_response") == "stated"
        and merged.get("stated_price_cents") is None
    ):
        raise ValueError("Stated price requires an amount")
    timestamp = now()
    effective_user_id = user_id if user_id is not None else old.get("user_id")
    if old:
        pid = old["id"]
        updates = dict(values, label=label.strip(), updated_at=timestamp)
        if user_id is not None and old.get("user_id") is None:
            updates["user_id"] = user_id
        conn.execute(
            "UPDATE pilot_records SET "
            + ",".join(f"{k}=?" for k in updates)
            + " WHERE id=?",
            (*updates.values(), pid),
        )
    else:
        updates = dict(
            user_id=user_id,
            label=label.strip(),
            stage="recruited",
            created_at=timestamp,
            updated_at=timestamp,
            **{k: v for k, v in values.items() if k != "stage"},
        )
        updates["stage"] = values.get("stage", "recruited")
        pid = conn.execute(
            "INSERT INTO pilot_records ("
            + ",".join(updates)
            + ") VALUES ("
            + ",".join("?" for _ in updates)
            + ")",
            tuple(updates.values()),
        ).lastrowid
    stage = values.get("stage", old.get("stage", "recruited"))
    if stage != old.get("stage"):
        record(
            conn,
            "pilot_stage_changed",
            {"stage": stage},
            user_id=effective_user_id,
            pilot_id=pid,
            source="pilot",
        )
    response = merged.get("price_response")
    if response and (
        response != old.get("price_response")
        or merged.get("stated_price_cents") != old.get("stated_price_cents")
    ):
        props = {"response": response}
        if response == "stated":
            props["amount_bucket"] = amount_bucket(merged["stated_price_cents"])
        record(
            conn,
            "price_stated",
            props,
            user_id=effective_user_id,
            pilot_id=pid,
            source="pilot",
        )
    if (
        values.get("paid_amount_cents", 0) > 0
        and not (old.get("paid_amount_cents") or 0) > 0
    ):
        conn.execute(
            "UPDATE pilot_records SET paid_started_at=COALESCE(paid_started_at,?) WHERE id=?",
            (timestamp, pid),
        )
        record(
            conn,
            "paid_pilot_started",
            {"amount_bucket": amount_bucket(values["paid_amount_cents"])},
            user_id=effective_user_id,
            pilot_id=pid,
            source="pilot",
        )
    return pid


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in (
        "report",
        "prune",
        "set-source",
        "set-admin",
        "pilot-upsert",
        "set-decision",
    ):
        sub = subs.add_parser(command)
        sub.add_argument("--db", required=True)
        if command in ("set-source", "set-admin"):
            who = sub.add_mutually_exclusive_group(required=True)
            who.add_argument("--user-id", type=int)
            who.add_argument("--username")
        if command in ("report", "set-decision"):
            sub.add_argument("--week", required=command == "set-decision")
        if command == "report":
            sub.add_argument("--save-snapshot", action="store_true")
        if command == "set-source":
            sub.add_argument("--source", choices=SOURCES, required=True)
            sub.add_argument("--backfill", action="store_true")
        if command == "set-admin":
            sub.add_argument("--revoke", action="store_true")
        if command == "set-decision":
            sub.add_argument("--decision", required=True)
        if command == "pilot-upsert":
            sub.add_argument("--user-id", type=int)
            sub.add_argument("--pilot-id", type=int)
            sub.add_argument("--label", required=True)
            sub.add_argument("--stage", choices=STAGES)
            sub.add_argument("--price-response", choices=("stated", "no", "maybe"))
            for key in ("stated-price-cents", "paid-amount-cents"):
                sub.add_argument("--" + key, type=int)
            sub.add_argument("--hand-fixes", dest="hand_fixes_remaining")
            sub.add_argument("--note")
    args = parser.parse_args(argv)
    try:
        import store

        store.init_db(args.db)
        with connect(args.db) as conn:
            prune(conn)
            if args.command in ("set-source", "set-admin"):
                uid = args.user_id
                if args.username is not None:
                    row = conn.execute(
                        "SELECT id FROM users WHERE username=?",
                        (store.normalize_identity(args.username),),
                    ).fetchone()
                    uid = row[0] if row else None
                if (
                    not uid
                    or not conn.execute(
                        "SELECT 1 FROM users WHERE id=?", (uid,)
                    ).fetchone()
                ):
                    raise ValueError("User not found")
                if args.command == "set-source":
                    set_source(conn, uid, args.source, args.backfill)
                else:
                    conn.execute(
                        "UPDATE users SET is_admin=? WHERE id=?",
                        (int(not args.revoke), uid),
                    )
                print(f"Updated user ID {uid}")
            elif args.command == "report":
                print(report(conn, args.week, args.save_snapshot))
            elif args.command == "prune":
                print("Raw retention applied")
            elif args.command == "set-decision":
                if not 1 <= len(args.decision.strip()) <= 2000:
                    raise ValueError("Decision must contain 1 to 2000 characters")
                conn.execute(
                    "INSERT OR REPLACE INTO measurement_weekly_decisions VALUES (?,?,?)",
                    (str(week_start(args.week)), args.decision.strip(), now()),
                )
                print("Decision saved")
            else:
                fields = {
                    k: v
                    for k, v in vars(args).items()
                    if k not in ("command", "db") and v is not None
                }
                print("Updated pilot ID " + str(pilot_upsert(conn, **fields)))
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.exit(2, f"Measurement command failed: {exc}\n")


if __name__ == "__main__":
    main()
