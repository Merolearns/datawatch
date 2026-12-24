"""Sighting and re-auth failure schema helper (track NY).

Extracted verbatim from reauth_limiter: _ensure_sighting_tables
creates the previous-secret sighting and alert-claim tables and
the ops re-auth failures table, migrating columns added by
later tracks in place. It runs SQL on the connection it is
handed and uses no module globals, so it stands alone here;
reauth_limiter imports it back and re-exports it, and reauth
re-exports it from there, so every existing caller is
unchanged. Patch the name here (reauth_sighting_schema), not
in reauth_limiter or reauth. Leaf module: imports nothing.
"""


def _ensure_sighting_tables(conn):
    """Sighting and alert-claim tables, with columns added
    by later tracks migrated in place."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_sightings ("
        "secret_hash TEXT PRIMARY KEY, "
        "key_id TEXT, first_seen TEXT NOT NULL, "
        "last_seen TEXT NOT NULL DEFAULT '')")
    columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(previous_secret_sightings)")]
    if "last_seen" not in columns:
        conn.execute(
            "ALTER TABLE previous_secret_sightings "
            "ADD COLUMN last_seen TEXT NOT NULL "
            "DEFAULT ''")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_alerts ("
        "secret_hash TEXT NOT NULL, "
        "alert_date TEXT NOT NULL, "
        "sent INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (secret_hash, alert_date))")
    # Track BT: alert snoozes and rotation-date
    # corrections, keyed by secret hash like sightings.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_alert_snoozes ("
        "secret_hash TEXT PRIMARY KEY, "
        "key_id TEXT, snoozed_until TEXT NOT NULL, "
        "created_at TEXT NOT NULL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_since_corrections ("
        "secret_hash TEXT PRIMARY KEY, "
        "key_id TEXT, corrected_since TEXT NOT NULL, "
        "reason TEXT NOT NULL, "
        "actor_user_id INTEGER, "
        "created_at TEXT NOT NULL)")
    # Track BX: step-up re-auth failures persist in
    # the database so a restart cannot reset the limit.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "ops_reauth_failures ("
        "user_id INTEGER NOT NULL, "
        "failed_at REAL NOT NULL)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ops_reauth_failures_user_time "
        "ON ops_reauth_failures (user_id, failed_at)")
    # Track BY: hashed client address per failure, so
    # spraying many admins from one address, or many
    # addresses at once, hits its own cap. Hash only,
    # same keying as the login throttle.
    reauth_columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(ops_reauth_failures)")]
    if "ip_key" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN ip_key TEXT NOT NULL DEFAULT ''")
    # Track CA: reserved attempt rows carry a short
    # lease, and a success clears only the admin scope
    # while address and global history stays counted.
    if "reserved" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN reserved INTEGER NOT NULL "
            "DEFAULT 0")
    if "admin_cleared" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN admin_cleared INTEGER NOT NULL "
            "DEFAULT 0")
    # Track CC: expired reservations are kept as cycle
    # history so repeated reserve-and-expire cycles count
    # toward the admin cap past a free threshold, and a
    # heartbeat can extend a live reservation lease only
    # within a bounded total from when it was reserved.
    if "cycle" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN cycle INTEGER NOT NULL "
            "DEFAULT 0")
    if "admin_only" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN admin_only INTEGER NOT NULL "
            "DEFAULT 0")
    if "reserved_since" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN reserved_since REAL NOT NULL "
            "DEFAULT 0")
    # Track DC: step-up checks for webhook signing
    # changes share this limiter machinery but not
    # the ops pool, so signing failures cannot lock
    # admin ops actions and the reverse.
    if "pool" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN pool TEXT NOT NULL "
            "DEFAULT 'ops'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ops_reauth_failures_ip_time "
        "ON ops_reauth_failures (ip_key, failed_at)")
    columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(previous_secret_alerts)")]
    if "sent" not in columns:
        # Claims from before the pending/sent split were
        # burned at claim time, so they count as sent.
        conn.execute(
            "ALTER TABLE previous_secret_alerts "
            "ADD COLUMN sent INTEGER NOT NULL DEFAULT 1")
