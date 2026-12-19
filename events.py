"""Private first-party measurement. No client data belongs in this module."""

import argparse
import sqlite3
from datetime import datetime, timezone

import dbconn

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
    archived_week_report,
    now,
    report,
    retention_cutoff,
    week_start,
)

from events_account import (  # noqa: F401  (re-exported)
    anonymize_account,
    export,
    prune,
    set_source,
)

from events_pilot import pilot_upsert  # noqa: F401  (re-exported)

from events_record import (  # noqa: F401  (re-exported)
    context,
    contract_run,
    contract_saved,
    isolated,
    record,
    result_properties,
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
