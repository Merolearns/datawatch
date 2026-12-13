"""Private first-party measurement. No client data belongs in this module."""

import argparse
import calendar
import contextvars
import hashlib
import json
import logging
import sqlite3
from contextlib import contextmanager
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

context = contextvars.ContextVar("measurement", default={})
STAGES = ("recruited", "activated", "repeat", "forwarded", "priced", "paid", "churned")
SOURCES = ("organic", "pilot")
BUCKETS = {
    "row_bucket": ("0", "1", "2-10", "11-100", "101-1000", "1001-10000", "10001+"),
    "violation_bucket": ("0", "1", "2-10", "11-100", "101-1000", "1001+"),
    "score_bucket": ("0-49", "50-79", "80-89", "90-94", "95-99", "100"),
    "delivery_index_bucket": ("0", "1", "2", "3", "4-5", "6-10", "11+"),
    "amount_bucket": ("0", "1-999", "1000-4999", "5000-9999", "10000-24999", "25000+"),
    "days_from_first_bucket": ("0", "1", "2-7", "8-30", "31-90", "91+"),
}
ENUMS = {
    **BUCKETS,
    "page": ("landing", "checker", "template", "example"),
    "referrer_class": ("direct", "internal", "search", "social", "other"),
    "file_type": ("csv", "xlsx", "json", "ndjson", "unknown"),
    "failure_class": (
        "too_large",
        "row_cap",
        "parse_error",
        "rate_limited",
        "busy",
        "missing_file",
        "other",
    ),
    "kind": ("clean", "bad", "violations"),
    "signup_source": ("checker_save", "direct", "template_page", "example_page", "unknown"),
    "origin": ("template", "example", "inferred", "manual", "clone", "checker_save", "unknown"),
    "template_variant": ("full", "required"),
    "contract_count_bucket": ("1", "2", "3", "4-5", "6-10", "11+"),
    "column_count_bucket": ("1", "2-5", "6-10", "11-25", "26-50", "51-100"),
    "run_source": ("manual", "scheduled", "api", "fetch", "other"),
    "expiry_days": ("1", "7", "30", "90", "other"),
    "open_kind": ("first", "repeat"),
    "viewer_kind": ("owner", "non_owner", "unknown"),
    "rule_kind": (
        "score_below",
        "errors_above",
        "row_count_change",
        "freshness_missed",
        "other",
    ),
    "stage": STAGES,
    "response": ("stated", "no", "maybe"),
}
SCHEMA = {
    "checker_page_view": ("page", "template_slug", "referrer_class", "utm_source"),
    "checker_run_completed": (
        "template_slug",
        "file_type",
        "row_bucket",
        "violation_bucket",
        "score_bucket",
    ),
    "checker_run_failed": ("template_slug", "failure_class"),
    "checker_download": ("kind", "template_slug"),
    "checker_template_suggested": ("template_slug",),
    "signup_completed": ("signup_source", "template_slug"),
    "contract_saved": (
        "is_first_contract",
        "origin",
        "template_slug",
        "template_variant",
        "contract_count_bucket",
    ),
    "second_contract_created": (
        "origin",
        "template_slug",
        "template_variant",
        "days_from_first_bucket",
    ),
    "contract_draft_inferred": (
        "file_type",
        "row_bucket",
        "column_count_bucket",
    ),
    "sample_dataset_created": (
        "row_bucket",
        "violation_bucket",
        "score_bucket",
    ),
    "contract_run": (
        "run_source",
        "delivery_index_bucket",
        "row_bucket",
        "violation_bucket",
        "score_bucket",
    ),
    "contract_repeat_3": ("days_from_first_bucket",),
    "share_link_created": ("expiry_days",),
    "share_link_opened": ("open_kind", "viewer_kind"),
    "alert_fired": ("rule_kind",),
    "pilot_stage_changed": ("stage",),
    "price_stated": ("response", "amount_bucket"),
    "paid_pilot_started": ("amount_bucket",),
}


def now():
    return datetime.now(timezone.utc).isoformat()


def connect(path):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    # Same per-connection settings as store._connect (duplicated because
    # store imports this module). WAL is persistent and set by init_db.
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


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


def bucket(value, bounds, labels):
    for bound, label in zip(bounds, labels):
        if value <= bound:
            return label
    return labels[-1]


def rows_bucket(n):
    return bucket(n, [0, 1, 10, 100, 1000, 10000], BUCKETS["row_bucket"])


def violations_bucket(n):
    return bucket(n, [0, 1, 10, 100, 1000], BUCKETS["violation_bucket"])


def score_bucket(n):
    for edge, label in zip((50, 80, 90, 95, 100), BUCKETS["score_bucket"]):
        if n < edge:
            return label
    return "100"


def delivery_bucket(n):
    return bucket(n, [0, 1, 2, 3, 5, 10], BUCKETS["delivery_index_bucket"])


def columns_bucket(n):
    return bucket(
        n,
        [1, 5, 10, 25, 50],
        ENUMS["column_count_bucket"],
    )


def amount_bucket(cents):
    return bucket(cents, [0, 999, 4999, 9999, 24999], BUCKETS["amount_bucket"])


def days_bucket(n):
    return bucket(n, [0, 1, 7, 30, 90], BUCKETS["days_from_first_bucket"])


def slug(value):
    # Only product-defined slugs are accepted, never arbitrary client strings.
    import checker

    return (
        value
        if value in checker.TEMPLATES
        or value in checker.EXAMPLES
        or value in ("inferred", "unknown")
        else None
    )


def sanitize(event_type, properties):
    if event_type not in SCHEMA:
        raise ValueError("Unknown measurement event")
    clean = {}
    for key, value in properties.items():
        if key not in SCHEMA[event_type]:
            continue
        if value is None:
            clean[key] = None
        elif key == "is_first_contract" and type(value) is bool:
            clean[key] = value
        elif key == "template_slug" and isinstance(value, str) and slug(value):
            clean[key] = value
        elif (
            key == "utm_source"
            and isinstance(value, str)
            and value
            in (
                "google",
                "bing",
                "duckduckgo",
                "linkedin",
                "facebook",
                "twitter",
                "x",
                "reddit",
                "newsletter",
                "pilot",
                "organic",
            )
        ):
            clean[key] = value
        elif key in ENUMS and type(value) is str and value in ENUMS[key]:
            clean[key] = value
    return clean


def anon_hash(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else None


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
    except Exception as exc:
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


def retention_cutoff(timestamp=None):
    dt = datetime.fromisoformat(timestamp) if timestamp else datetime.now(timezone.utc)
    month = dt.year * 12 + dt.month - 1 - 13
    year, month = divmod(month, 12)
    cutoff = dt.replace(
        year=year,
        month=month + 1,
        day=min(dt.day, calendar.monthrange(year, month + 1)[1]),
    )
    return cutoff


def prune(conn, timestamp=None):
    return conn.execute(
        "DELETE FROM measurement_events WHERE julianday(occurred_at) < julianday(?)",
        (retention_cutoff(timestamp).isoformat(),),
    ).rowcount


def week_start(value=None):
    d = date.fromisoformat(value) if value else datetime.now(timezone.utc).date()
    return d - timedelta(days=d.weekday())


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


FUNNEL = [
    ("page view", ("checker_page_view",)),
    ("checker run completed", ("checker_run_completed",)),
    ("checker download beacon", ("checker_download",)),
    ("signup", ("signup_completed",)),
    ("first contract", ("contract_saved",)),
    ("contract run", ("contract_run",)),
    ("repeat-3", ("contract_repeat_3",)),
    (
        "share opened or second contract",
        ("share_link_opened", "second_contract_created"),
    ),
    ("price stated", ("price_stated",)),
    ("paid pilot", ("paid_pilot_started",)),
]


def report(conn, week=None, save_snapshot=False):
    start = week_start(week)
    try:
        end = start + timedelta(days=7)
        previous = start - timedelta(days=7)
    except OverflowError:
        raise ValueError("Week date out of supported range") from None
    if start < retention_cutoff().date():
        snapshots = conn.execute(
            "SELECT source,metric,value FROM measurement_weekly_aggregates WHERE week_start=? ORDER BY source,metric",
            (str(start),),
        ).fetchall()
        lines = [
            f"DataWatch weekly measurement: {start} to {end} (UTC, end exclusive)",
            "Raw detail is outside the 13 calendar month retention window.",
        ]
        if snapshots:
            lines.append("Saved weekly aggregates: source | metric | value")
            lines.extend(
                f"{r['source']} | {r['metric']} | {r['value']}" for r in snapshots
            )
        else:
            lines.append("Counts unavailable: no saved aggregate snapshot.")
        decision = conn.execute(
            "SELECT decision FROM measurement_weekly_decisions WHERE week_start=?",
            (str(start),),
        ).fetchone()
        lines.extend(
            [
                "MRR: not available until billing exists.",
                "Decision: " + (decision[0] if decision else "No decision recorded."),
            ]
        )
        return "\n".join(lines)
    # Bounded reads only: the two-week window, anonymous-to-account
    # links, pilot stage history, and pilot delivery history. The report
    # never loads the whole retained history, so its cost stays linear
    # in the window plus pilot activity instead of growing with every
    # event ever recorded (the old version scanned all retained events
    # once per pilot, per headline, and per funnel step).
    def load(row):
        e = dict(row)
        e["props"] = json.loads(e["properties_json"])
        e["day"] = (
            datetime.fromisoformat(e["occurred_at"]).astimezone(timezone.utc).date()
        )
        return e

    window = [
        load(row)
        for row in conn.execute(
            "SELECT * FROM measurement_events"
            " WHERE occurred_at >= ? AND occurred_at < ?"
            " ORDER BY occurred_at,id",
            # Two days of slack: day membership is decided in UTC below,
            # and a stored offset can shift the string date by a day.
            ((previous - timedelta(days=2)).isoformat(), end.isoformat()),
        )
    ]
    current = [e for e in window if start <= e["day"] < end]
    prior = [e for e in window if previous <= e["day"] < start]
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

    def eligible(e, types):
        return (
            e["event_type"] in types
            and (
                e["event_type"] != "contract_saved"
                or e["props"].get("is_first_contract")
            )
            and (
                e["event_type"] != "price_stated"
                or e["props"].get("response") == "stated"
            )
        )

    lines = [
        f"DataWatch weekly measurement: {start} to {end} (UTC, end exclusive)",
        "Weekly steps are not a strict cohort; later steps can exceed earlier ones.",
        "Repeat deliveries and stated prices are the pilot signals.",
        "Headline (events this week, previous week, change):",
    ]
    metrics = {}
    headlines = [
        ("repeat-3 contracts", "contract_repeat_3"),
        ("stated prices", "price_stated"),
        ("paid pilots", "paid_pilot_started"),
        ("checker runs", "checker_run_completed"),
        ("signups", "signup_completed"),
        ("first contracts", "contract_saved"),
        ("inferred contract drafts", "contract_draft_inferred"),
        ("template suggestions", "checker_template_suggested"),
        ("sample datasets", "sample_dataset_created"),
    ]
    headline_types = {typ for _label, typ in headlines}
    # One pass over each period. Price and paid headlines count distinct
    # pilots or actors; the rest count events. Keys carry the source, or
    # None for the all-sources headline.
    headline_counts = {}
    for period, rows in (("current", current), ("prior", prior)):
        for e in rows:
            typ = e["event_type"]
            if typ not in headline_types or not eligible(e, (typ,)):
                continue
            for source in (None, e["source"]):
                key = (period, source, typ)
                if typ in ("price_stated", "paid_pilot_started"):
                    headline_counts.setdefault(key, set()).add(
                        ("pilot", e["pilot_id"]) if e["pilot_id"] else actor(e)
                    )
                else:
                    headline_counts[key] = headline_counts.get(key, 0) + 1

    def headline_count(period, source, typ):
        value = headline_counts.get((period, source, typ), 0)
        return len(value - {None}) if isinstance(value, set) else value

    for label, typ in headlines:
        a = headline_count("current", None, typ)
        b = headline_count("prior", None, typ)
        lines.append(f"{label}: {a} | {b} | {a - b:+d}")
        for source in SOURCES:
            metrics[source, label] = headline_count("current", source, typ)
    pilots = [dict(r) for r in conn.execute("SELECT * FROM pilot_records ORDER BY id")]

    stage_rows = [
        load(row)
        for row in conn.execute(
            "SELECT * FROM measurement_events"
            " WHERE event_type = 'pilot_stage_changed'"
            " AND pilot_id IS NOT NULL AND occurred_at < ?"
            " ORDER BY occurred_at,id",
            (end.isoformat(),),
        )
    ]

    def stages_at(boundary):
        state = {}
        for e in stage_rows:
            if e["day"] < boundary:
                state[e["pilot_id"]] = e["props"].get("stage")
        return Counter(
            stage for stage in state.values() if stage not in ("recruited", "churned")
        )

    active_now, active_before = stages_at(end), stages_at(start)
    for stage in STAGES:
        if stage in ("recruited", "churned"):
            continue
        a, b = active_now[stage], active_before[stage]
        lines.append(f"active pilots {stage}: {a} | {b} | {a - b:+d}")
        metrics["pilot", "active pilots " + stage] = a
    stages = Counter(
        p["stage"] for p in pilots if p["stage"] not in ("recruited", "churned")
    )
    lines += [
        "Active pilots by recorded stage (current state): "
        + json.dumps(stages, sort_keys=True),
        "MRR: not available until billing exists.",
        "Recorded paid pilot amounts (current records, cents): "
        + str(sum(p["paid_amount_cents"] or 0 for p in pilots)),
        "Funnel: step | organic actors (conversion) | pilot actors (conversion)",
    ]
    # One pass over the current week feeds the funnel, the template
    # leaderboard, and checker failures.
    funnel_types = dict(FUNNEL)
    labels_by_type = defaultdict(list)
    for label, types in FUNNEL:
        for typ in types:
            labels_by_type[typ].append(label)
    funnel_actors = defaultdict(set)
    leaderboard = defaultdict(Counter)
    leaderboard_kinds = [
        "checker_page_view",
        "checker_run_completed",
        "checker_download",
        "signup_completed",
    ]
    failures = Counter()
    failures_by_source = Counter()
    for e in current:
        for label in labels_by_type.get(e["event_type"], ()):
            if eligible(e, funnel_types[label]):
                funnel_actors[e["source"], label].add(actor(e))
        if e["event_type"] in leaderboard_kinds:
            leaderboard[e["source"], e["props"].get("template_slug") or "unknown"][
                e["event_type"]
            ] += 1
        if e["event_type"] == "checker_run_failed":
            failure = e["props"].get("failure_class", "other")
            failures[failure] += 1
            failures_by_source[e["source"], failure] += 1
    prior_counts = {}
    for label, _types in FUNNEL:
        cells = []
        for source in SOURCES:
            n = len(funnel_actors[source, label] - {None})
            denom = prior_counts.get(source)
            conversion = f"{n / denom:.1%}" if denom else "n/a"
            cells.append(f"{n} ({conversion})")
            metrics[source, "funnel:" + label] = n
            prior_counts[source] = n
        lines.append(label + " | " + " | ".join(cells))
    lines.append(
        "Template leaderboard: source | slug | page views | runs | download beacons | signups"
    )
    for (source, template), counts in sorted(leaderboard.items()):
        lines.append(
            f"{source} | {template} | "
            + " | ".join(str(counts[k]) for k in leaderboard_kinds)
        )
        for k in leaderboard_kinds:
            metrics[source, f"template:{template}:{k}"] = counts[k]
    lines.append(
        "Pilots (retained event history through week end): label/id | stage | deliveries on one contract | repeat contracts | forwarded opens | hand-fixes | price answer | criteria"
    )
    # Pilot delivery and forwarding history, fetched once for all pilots
    # instead of scanning the full history per pilot.
    pilot_history = defaultdict(list)
    if pilots:
        for row in conn.execute(
            "SELECT p.id AS pilot_pk, e.* FROM pilot_records p"
            " JOIN measurement_events e"
            " ON e.pilot_id = p.id"
            " OR (p.user_id IS NOT NULL AND e.user_id = p.user_id)"
            " WHERE e.event_type IN ('contract_run', 'share_link_opened')"
            " AND e.occurred_at < ?",
            (end.isoformat(),),
        ):
            pilot_history[row["pilot_pk"]].append(load(row))
    for p in pilots:
        history = [e for e in pilot_history[p["id"]] if e["day"] < end]
        deliveries = defaultdict(set)
        for e in history:
            if (
                e["event_type"] == "contract_run"
                and e["dataset_id"] is not None
                and e["props"].get("run_source") in ("manual", "api", "fetch")
            ):
                deliveries[e["dataset_id"]].add(e["day"])
        maximum = max(map(len, deliveries.values()), default=0)
        repeats = sum(len(ds) >= 3 for ds in deliveries.values())
        if p["user_id"] is not None and end > datetime.now(timezone.utc).date():
            counters = conn.execute(
                "SELECT measurement_delivery_count, measurement_repeat_3 FROM datasets WHERE user_id=?",
                (p["user_id"],),
            ).fetchall()
            if counters:
                maximum = max(maximum, max(r[0] for r in counters))
                repeats = max(repeats, sum(bool(r[1]) for r in counters))
        forwarded = sum(
            e["event_type"] == "share_link_opened"
            and e["props"].get("viewer_kind") == "non_owner"
            for e in history
        )
        priced = p["price_response"] == "stated" or p["paid_amount_cents"] is not None
        criteria = f"deliveries={maximum >= 3}, forwarded={forwarded > 0}, price_or_paid={priced}"
        lines.append(
            f"{p['label']}/{p['id']} | {p['stage']} | {maximum} | {repeats} | {forwarded} | {p['hand_fixes_remaining'] or 'not recorded'} | {p['price_response'] or 'not recorded'} {p['stated_price_cents'] if p['stated_price_cents'] is not None else ''} | {criteria}"
        )
        if p["note"]:
            lines.append("Pilot check-in note: " + p["note"])
    for failure in failures:
        for source in SOURCES:
            metrics[source, "failure:" + failure] = failures_by_source[
                source, failure
            ]
    lines += [
        "Checker failures: " + json.dumps(failures, sort_keys=True),
        "Support questions: not tracked; no source exists.",
        "Forwarded means a non-owner session. A logged-out owner counts as non-owner.",
        "Pilot state, hand-fixes, and price answers are current records; delivery history is limited by raw retention.",
    ]
    decision = conn.execute(
        "SELECT decision FROM measurement_weekly_decisions WHERE week_start=?",
        (str(start),),
    ).fetchone()
    lines.append("Decision: " + (decision[0] if decision else "No decision recorded."))
    if save_snapshot:
        conn.execute(
            "DELETE FROM measurement_weekly_aggregates WHERE week_start=?",
            (str(start),),
        )
        for (source, metric), value in metrics.items():
            conn.execute(
                "INSERT OR REPLACE INTO measurement_weekly_aggregates VALUES (?,?,?,?,?)",
                (str(start), source, metric, value, now()),
            )
    return "\n".join(lines)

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
