"""Private first-party measurement. No client data belongs in this module."""

import argparse
import sqlite3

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

from events_init_schema import init_schema  # noqa: F401  (re-exported)


def connect(path):
    return dbconn.connect(path)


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
