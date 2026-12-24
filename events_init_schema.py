"""Measurement schema setup for the events store.

Owns the one-time table, column, and index creation plus the legacy
backfill for the measurement tables. Behavior is unchanged from when
this lived in events; patch this module for schema setup behavior.
"""

from datetime import datetime, timezone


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
