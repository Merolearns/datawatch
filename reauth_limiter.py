"""Ops step-up re-auth limiter core (track IC).

Extracted verbatim from reauth.py: the limiter constants, the
row purge and moment helpers, and the locked / failures-in-window
/ spray-locked checks. reauth re-exports every name here so
existing callers are unchanged; patch these names here
(reauth_limiter), not in reauth or store, because the resident
reservation code in reauth reads the constants and helpers
through this module. The shared sighting schema helper moved
with this slice because the checks need its tables and one
helper creates both the sighting and limiter tables; reauth
imports it back for the reservation lifecycle. Leaf module:
imports dbconn, timeutil, and the standard library only.
"""

from datetime import datetime, timezone

import dbconn
import timeutil

_connect = dbconn.connect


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


OPS_REAUTH_LIMIT = 5
OPS_REAUTH_IP_LIMIT = 15
OPS_REAUTH_GLOBAL_LIMIT = 30
OPS_REAUTH_WINDOW_SECONDS = 900
# Track CE: an unheartbeated reservation (hung or
# crashed check) frees its slot after thirty seconds;
# a live check heartbeats well inside that, so the
# shorter lease only bites checks nobody is running.
OPS_REAUTH_RESERVATION_LEASE_SECONDS = 30
# Track CE: in-flight reservations cap separately from
# the failure caps above. Hung reservations can fill
# the in-flight slots and make new checks wait half a
# minute, but they never trigger a fifteen-minute
# failure lockout for anyone: only confirmed failures
# (and converted cycle expiries, admin scope only)
# count toward the failure caps. The in-flight caps
# are the parallel-guess bound while checks run.
OPS_REAUTH_INFLIGHT_ADMIN_LIMIT = 2
OPS_REAUTH_INFLIGHT_IP_LIMIT = 5
OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT = 12
# Track CC: the first few expired reservations inside
# the window are free (a crash mid-check stays cheap);
# each expiry past that counts as a failure toward the
# admin cap, so one session cannot hold step-up checks
# blocked forever by reserving and letting slots expire.
OPS_REAUTH_CYCLE_FREE_LIMIT = 3
# A heartbeat may extend a reservation lease while
# verification is still running, but never past this
# total from the original reservation. The bound stays
# well under a third of the window (track CC review):
# even at maximum lease length, repeated expiries
# convert fast enough to reach the admin cap inside
# one window instead of cycling forever below it.
OPS_REAUTH_RESERVATION_MAX_SECONDS = 150


def _purge_ops_reauth_rows(conn, stamp):
    """Drop rows past the fifteen-minute window and
    settle reserved rows past their lease (tracks CA,
    CC): a crash between reserving an attempt slot and
    verifying the password must not count for the whole
    window, but repeated expired reservations past the
    free threshold convert into failures counted toward
    the admin cap only, stamped at lease expiry so a
    late purge cannot stretch the penalty. Free expiries
    stay as cycle history until they leave the window.
    Returns rows deleted plus expiries settled."""
    expired = conn.execute(
        "SELECT rowid, user_id, failed_at, pool "
        "FROM ops_reauth_failures "
        "WHERE reserved = 1 AND failed_at <= ? "
        "AND failed_at > ? "
        "ORDER BY failed_at, rowid",
        (stamp - OPS_REAUTH_RESERVATION_LEASE_SECONDS,
         stamp - OPS_REAUTH_WINDOW_SECONDS
         - OPS_REAUTH_RESERVATION_LEASE_SECONDS)).fetchall()
    for row in expired:
        prior = conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND cycle = 1 AND failed_at > ?",
            (row[1], row[3],
             stamp - OPS_REAUTH_WINDOW_SECONDS)
        ).fetchone()[0]
        expiry = row[2] + OPS_REAUTH_RESERVATION_LEASE_SECONDS
        if prior >= OPS_REAUTH_CYCLE_FREE_LIMIT:
            conn.execute(
                "UPDATE ops_reauth_failures "
                "SET reserved = 0, cycle = 1, "
                "admin_only = 1, failed_at = ? "
                "WHERE rowid = ? AND reserved = 1",
                (expiry, row[0]))
        else:
            conn.execute(
                "UPDATE ops_reauth_failures "
                "SET reserved = 2, cycle = 1, "
                "admin_only = 1, failed_at = ? "
                "WHERE rowid = ? AND reserved = 1",
                (expiry, row[0]))
    cursor = conn.execute(
        "DELETE FROM ops_reauth_failures "
        "WHERE failed_at <= ?",
        (stamp - OPS_REAUTH_WINDOW_SECONDS,))
    return cursor.rowcount + len(expired)


def _ops_reauth_moment(now):
    moment = now or timeutil.utc_now()
    return moment.timestamp()


def ops_reauth_locked(db_path, user_id, now=None,
                      pool="ops"):
    """True when this admin has five failed step-up
    checks inside fifteen minutes (track BX). Stored
    in the database, so the limit survives a restart;
    rows past the window are purged on every check."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        row = conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND admin_cleared = 0 AND reserved = 0",
            (user_id, pool)).fetchone()
    return bool(row and row[0] >= OPS_REAUTH_LIMIT)


def ops_reauth_failures_in_window(db_path, user_id,
                                   now=None, pool="ops"):
    """Failed step-up checks inside the window, and
    when the oldest leaves it (track BX review: the
    operator sees attempts left and the unlock time
    instead of a surprise lockout)."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        rows = conn.execute(
            "SELECT failed_at FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND admin_cleared = 0 AND reserved = 0 "
            "ORDER BY failed_at",
            (user_id, pool)).fetchall()
    unlock = ""
    if rows:
        unlock = datetime.fromtimestamp(
            rows[0][0] + OPS_REAUTH_WINDOW_SECONDS,
            timezone.utc).strftime("%H:%M UTC")
    return len(rows), unlock


def ops_reauth_spray_locked(db_path, ip_key, now=None,
                            pool="ops",
                            global_cap=True):
    """Spray caps across admins (track BY): one client
    address failing against many admins, or failures
    from everywhere at once, lock step-up checks even
    when no single admin reached the per-admin limit.
    Returns (scope, unlock) with scope "ip", "global",
    or "" when neither cap is hit. Signing in is never
    affected; this only gates the ops password check."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        ip_rows = conn.execute(
            "SELECT failed_at FROM ops_reauth_failures "
            "WHERE ip_key = ? AND pool = ? "
            "AND admin_only = 0 AND reserved = 0 "
            "ORDER BY failed_at",
            (ip_key or "", pool)).fetchall() if ip_key else []
        all_rows = conn.execute(
            "SELECT failed_at FROM ops_reauth_failures "
            "WHERE pool = ? AND admin_only = 0 "
            "AND reserved = 0 "
            "ORDER BY failed_at", (pool,)).fetchall()
    caps = [("ip", ip_rows, OPS_REAUTH_IP_LIMIT)]
    if global_cap:
        caps.append(("global", all_rows,
                     OPS_REAUTH_GLOBAL_LIMIT))
    for scope, rows, limit in caps:
        if len(rows) >= limit:
            unlock = datetime.fromtimestamp(
                rows[0][0] + OPS_REAUTH_WINDOW_SECONDS,
                timezone.utc).strftime("%H:%M UTC")
            return scope, unlock
    return "", ""
