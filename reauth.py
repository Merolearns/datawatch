"""Ops step-up re-authentication (track EM store split phase 3).

Extracted verbatim from store.py; store re-exports every name here
so existing callers are unchanged. Leaf module: imports dbconn,
timeutil, audit, and the standard library only. The sighting
schema helper moved with this slice because it also creates the
ops_reauth_failures table; store re-exports it for the
previous-secret functions that remain there.
"""

from datetime import datetime, timezone

import audit as _audit_module
import dbconn
import timeutil

_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table


def _connect(db_path):
    return dbconn.connect(db_path)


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


def record_ops_reauth_failure(db_path, user_id,
                              now=None, ip_key="",
                              reserve=False, pool="ops",
                              global_cap=True):
    """Record one failed step-up check (track BX), or
    reserve an attempt slot before verification when
    reserve is set (tracks BY, CA). Reservations count
    toward the separate in-flight caps (track CE) for
    a thirty-second lease, extended by heartbeat while
    verification runs, then expire unless confirmed as
    a failure; they never count toward the failure
    caps, so hung checks cannot lock anyone out.
    Failures past any failure limit are not recorded,
    so retrying while locked never extends the wait."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # Atomic purge, count, and insert (track BX
        # review): parallel requests must not all read
        # a count below the limit in one burst.
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        counts = conn.execute(
            "SELECT "
            "SUM(user_id = ? AND admin_cleared = 0 "
            "AND reserved = 0), "
            "SUM(ip_key = ? AND admin_only = 0 "
            "AND reserved = 0), "
            "SUM(admin_only = 0 AND reserved = 0), "
            "SUM(user_id = ? AND reserved = 1), "
            "SUM(ip_key = ? AND reserved = 1), "
            "SUM(reserved = 1) "
            "FROM ops_reauth_failures WHERE pool = ?",
            (user_id, ip_key or "",
             user_id, ip_key or "", pool)).fetchone()
        (user_count, ip_count, total, user_inflight,
         ip_inflight, total_inflight) = (
            counts[0] or 0, counts[1] or 0,
            counts[2] or 0, counts[3] or 0,
            counts[4] or 0, counts[5] or 0)
        failures_ok = (
            user_count < OPS_REAUTH_LIMIT
            and (not ip_key
                 or ip_count < OPS_REAUTH_IP_LIMIT)
            and (not global_cap
                 or total < OPS_REAUTH_GLOBAL_LIMIT))
        inflight_ok = (
            user_inflight
            < OPS_REAUTH_INFLIGHT_ADMIN_LIMIT
            and (not ip_key
                 or ip_inflight
                 < OPS_REAUTH_INFLIGHT_IP_LIMIT)
            and total_inflight
            < OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT)
        if failures_ok and (inflight_ok
                            or not reserve):
            cursor = conn.execute(
                "INSERT INTO ops_reauth_failures "
                "(user_id, failed_at, ip_key, reserved, "
                "reserved_since, pool) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, stamp, ip_key or "",
                 1 if reserve else 0,
                 stamp if reserve else 0, pool))
            return cursor.lastrowid
    return None


def heartbeat_ops_reauth_reservation(db_path, row_id,
                                     now=None):
    """Extend a live reservation lease while password
    verification is still running (track CC), so a slow
    check under load does not lose its slot and admit an
    extra guessing wave. Bounded: the lease never
    extends past the maximum total from the original
    reservation, and an already-expired reservation is
    never resurrected. Returns True when extended."""
    if not row_id:
        return False
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET failed_at = MIN(?, reserved_since + ?) "
            "WHERE rowid = ? AND reserved = 1 "
            "AND failed_at > ? "
            "AND reserved_since > 0 "
            "AND reserved_since > ?",
            (stamp,
             OPS_REAUTH_RESERVATION_MAX_SECONDS
             - OPS_REAUTH_RESERVATION_LEASE_SECONDS,
             row_id,
             stamp - OPS_REAUTH_RESERVATION_LEASE_SECONDS,
             stamp - OPS_REAUTH_RESERVATION_MAX_SECONDS))
        return cursor.rowcount > 0


def release_ops_reauth_attempt(db_path, row_id):
    """Drop a reserved attempt row after a successful
    check (track BY review): the reservation holds an
    in-flight slot while verification runs (track CE),
    so a parallel burst cannot guess past the
    in-flight caps."""
    if not row_id:
        return
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "DELETE FROM ops_reauth_failures "
            "WHERE rowid = ? AND reserved = 1",
            (row_id,))


def confirm_ops_reauth_failure(db_path, row_id,
                               user_id=None, ip_key="",
                               now=None, pool="ops"):
    """Convert a reserved attempt slot into a recorded
    failure after the password check fails (track CA):
    the row then counts for the full window instead of
    expiring with the reservation lease. Confirmation
    is stamped at confirmation time and re-inserts the
    failure if a slow verification outlived the lease
    and the row was already purged, so slowing the
    check down cannot make a failure vanish."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET reserved = 0, cycle = 0, "
            "admin_only = 0, reserved_since = 0, "
            "failed_at = ? "
            "WHERE rowid = ?",
            (stamp, row_id)) if row_id else None
        if (cursor is None or cursor.rowcount == 0) \
                and user_id is not None:
            conn.execute(
                "INSERT INTO ops_reauth_failures "
                "(user_id, failed_at, ip_key, reserved, "
                "pool) VALUES (?, ?, ?, 0, ?)",
                (user_id, stamp, ip_key or "", pool))


def purge_ops_reauth_failures(db_path, now=None):
    """Delete expired limiter rows (tracks CA, CC):
    failures past the window, with reservations past
    their lease settled as cycle history or admin-cap
    failures. The scheduler runs this hourly so rows do
    not linger until the next password check. Returns
    the count deleted plus expiries settled."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        return _purge_ops_reauth_rows(conn, stamp)


def settle_interrupted_reservations(db_path, now=None,
                                    started_before=None):
    """Settle reservations left by a previous process
    (track CE): a deploy or restart mid-check is not
    the admin cycling slots, so reservations that
    predate this process settle free once, consuming
    none of the cycle allowance and converting to no
    failure. The app runs this on its first request,
    scoped to reservations created before it started
    (track CE review), so a rolling deploy cannot
    settle checks the old instance started after the
    new one; settled rows are marked so a later
    restart does not settle them again. A check that
    somehow still confirms afterwards records its
    failure as usual. Returns how many settled."""
    stamp = _ops_reauth_moment(now)
    scope = ""
    params = [OPS_REAUTH_RESERVATION_LEASE_SECONDS, stamp]
    if started_before is not None:
        scope = (" AND (reserved_since = 0 "
                 "OR reserved_since < ?)")
        params.append(started_before)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET reserved = 2, cycle = 0, "
            "admin_only = 1, "
            "failed_at = CASE WHEN reserved_since > 0 "
            "THEN reserved_since + ? ELSE ? END "
            "WHERE reserved = 1" + scope,
            params)
        return cursor.rowcount


def ops_reauth_inflight(db_path, now=None, pool="ops"):
    """Live in-flight password checks and the oldest
    one's age in seconds (track CE), for the ops
    page. Count and age only, never whose checks they
    are. Expired reservations settle first, so a hung
    check stops showing once its lease runs out."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        row = conn.execute(
            "SELECT COUNT(*), "
            "MIN(CASE WHEN reserved_since > 0 "
            "THEN reserved_since ELSE failed_at END) "
            "FROM ops_reauth_failures "
            "WHERE reserved = 1 AND pool = ?",
            (pool,)).fetchone()
    count = row[0] or 0
    if not count or row[1] is None:
        return 0, None
    return count, max(0, int(stamp - row[1]))


def ops_reauth_inflight_scope(db_path, user_id,
                              ip_key="", now=None,
                              pool="ops"):
    """Which in-flight cap is full (track CE review):
    "admin", "ip", "global", or "" when none is, so
    the busy refusal can name the scope instead of
    leaving the operator to guess."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        counts = conn.execute(
            "SELECT "
            "SUM(user_id = ? AND reserved = 1), "
            "SUM(ip_key = ? AND reserved = 1), "
            "SUM(reserved = 1) "
            "FROM ops_reauth_failures WHERE pool = ?",
            (user_id, ip_key or "", pool)).fetchone()
    if (counts[0] or 0) >= OPS_REAUTH_INFLIGHT_ADMIN_LIMIT:
        return "admin"
    if ip_key and (counts[1] or 0) >= \
            OPS_REAUTH_INFLIGHT_IP_LIMIT:
        return "ip"
    if (counts[2] or 0) >= \
            OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT:
        return "global"
    return ""


def reset_ops_reauth_failures(db_path, user_id,
                              before_row_id=None,
                              pool="ops"):
    """Clear this admin's step-up failures after a
    successful check (tracks BX, CA). Only the admin
    scope clears: the rows stay counted toward the
    address and global spray caps until they leave
    the window, so one success cannot wash out a
    spray history. Failures confirmed while this
    check was verifying (row ids after the successful
    attempt's reservation) still count: a slow success
    must not launder guesses made alongside it. Cycle
    history from expired reservations (track CC) clears
    with the same bound, so a proven admin regains the
    free expiry threshold."""
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # The bound includes the successful attempt's
        # own row: if its reservation expired and
        # settled as a converted cycle failure while
        # verification ran, the proven success clears
        # it. Guesses confirmed alongside carry later
        # row ids and still count.
        bound = " AND rowid <= ?" if before_row_id else ""
        params = ((user_id, pool, before_row_id)
                  if before_row_id else (user_id, pool))
        conn.execute(
            "UPDATE ops_reauth_failures "
            "SET admin_cleared = 1, cycle = 0 "
            "WHERE user_id = ? AND pool = ? "
            "AND reserved = 0" + bound,
            params)
        conn.execute(
            "DELETE FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND reserved = 2" + bound,
            params)


def audit_ops_reauth_failure(db_path, actor_user_id,
                             action, pool="ops",
                             dataset_id=None):
    """Audit a failed step-up password check (track
    BV; signing pool track DC). Action name only,
    never the password or any secret value."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        if pool == "ops":
            _audit(
                conn,
                "previous_secret_ops_reauth_failed",
                "Admin ops step-up password check failed",
                actor_user_id=actor_user_id, action=action)
        else:
            _audit(
                conn, "webhook_signing_step_up_failed",
                "Webhook signing step-up password "
                "check failed",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id, action=action)


def audit_ops_reauth_spray_lock(db_path, actor_user_id,
                                action, scope,
                                pool="ops",
                                dataset_id=None):
    """Audit a spray-cap refusal (track BY). Scope and
    action names only, never the address or password."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        # One audit per scope per window (track BY
        # review): locked refusals are cheap to trigger
        # and must not flood the audit log.
        event = (
            "previous_secret_ops_reauth_spray_locked"
            if pool == "ops" else
            "webhook_signing_step_up_spray_locked")
        recent = conn.execute(
            "SELECT 1 FROM audit_log WHERE event_type = ? "
            "AND metadata_json LIKE ? "
            "AND created_at >= datetime('now', "
            "'-15 minutes') LIMIT 1",
            (event,
             '%"scope": "' + scope + '"%')).fetchone()
        if recent:
            return
        _audit(
            conn, event,
            "Admin ops step-up locked by spray limit"
            if pool == "ops" else
            "Webhook signing step-up locked by "
            "spray limit",
            actor_user_id=actor_user_id, action=action,
            dataset_id=dataset_id, scope=scope)


def audit_ops_reauth_inflight_refusal(db_path,
                                      actor_user_id,
                                      action, pool="ops",
                                      dataset_id=None):
    """Audit an in-flight saturation refusal (track
    CE). Action name only, never the address or
    password; one audit per window so cheap refusals
    cannot flood the log."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        event = (
            "previous_secret_ops_reauth_inflight_refused"
            if pool == "ops" else
            "webhook_signing_step_up_inflight_refused")
        recent = conn.execute(
            "SELECT 1 FROM audit_log WHERE event_type = ? "
            "AND created_at >= datetime('now', "
            "'-15 minutes') LIMIT 1",
            (event,)).fetchone()
        if recent:
            return
        _audit(
            conn, event,
            "Admin ops step-up refused, checks in flight"
            if pool == "ops" else
            "Webhook signing step-up refused, "
            "checks in flight",
            actor_user_id=actor_user_id, action=action,
            dataset_id=dataset_id)

