"""Ops step-up re-authentication (track EM store split phase 3).

Extracted verbatim from store.py; store re-exports every name
here so existing callers are unchanged. The limiter core
(constants, purge and moment helpers, locked / failures /
spray checks, and the shared sighting schema helper) lives in
reauth_limiter (track IC) and is re-exported here; patch those
names there, not here. The audit writers live in reauth_audit
(track HP) and are re-exported here; patch them there. What
remains here is the reservation lifecycle: record, heartbeat,
release, confirm, purge, settle, in-flight scope, and reset.
"""

import reauth_limiter
from reauth_audit import (  # noqa: F401  (re-exported)
    audit_ops_reauth_failure,
    audit_ops_reauth_inflight_refusal,
    audit_ops_reauth_spray_lock,
)
from reauth_limiter import (  # noqa: F401  (re-exported)
    OPS_REAUTH_CYCLE_FREE_LIMIT,
    OPS_REAUTH_GLOBAL_LIMIT,
    OPS_REAUTH_INFLIGHT_ADMIN_LIMIT,
    OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT,
    OPS_REAUTH_INFLIGHT_IP_LIMIT,
    OPS_REAUTH_IP_LIMIT,
    OPS_REAUTH_LIMIT,
    OPS_REAUTH_RESERVATION_LEASE_SECONDS,
    OPS_REAUTH_RESERVATION_MAX_SECONDS,
    OPS_REAUTH_WINDOW_SECONDS,
    _connect,
    _ensure_sighting_tables,
    _ops_reauth_moment,
    _purge_ops_reauth_rows,
    ops_reauth_failures_in_window,
    ops_reauth_locked,
    ops_reauth_spray_locked,
)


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
    stamp = reauth_limiter._ops_reauth_moment(now)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
        # Atomic purge, count, and insert (track BX
        # review): parallel requests must not all read
        # a count below the limit in one burst.
        conn.execute("BEGIN IMMEDIATE")
        reauth_limiter._purge_ops_reauth_rows(conn, stamp)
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
            user_count < reauth_limiter.OPS_REAUTH_LIMIT
            and (not ip_key
                 or ip_count < reauth_limiter.OPS_REAUTH_IP_LIMIT)
            and (not global_cap
                 or total < reauth_limiter.OPS_REAUTH_GLOBAL_LIMIT))
        inflight_ok = (
            user_inflight
            < reauth_limiter.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT
            and (not ip_key
                 or ip_inflight
                 < reauth_limiter.OPS_REAUTH_INFLIGHT_IP_LIMIT)
            and total_inflight
            < reauth_limiter.OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT)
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
    stamp = reauth_limiter._ops_reauth_moment(now)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET failed_at = MIN(?, reserved_since + ?) "
            "WHERE rowid = ? AND reserved = 1 "
            "AND failed_at > ? "
            "AND reserved_since > 0 "
            "AND reserved_since > ?",
            (stamp,
             reauth_limiter.OPS_REAUTH_RESERVATION_MAX_SECONDS
             - reauth_limiter.OPS_REAUTH_RESERVATION_LEASE_SECONDS,
             row_id,
             stamp - reauth_limiter.OPS_REAUTH_RESERVATION_LEASE_SECONDS,
             stamp - reauth_limiter.OPS_REAUTH_RESERVATION_MAX_SECONDS))
        return cursor.rowcount > 0


def release_ops_reauth_attempt(db_path, row_id):
    """Drop a reserved attempt row after a successful
    check (track BY review): the reservation holds an
    in-flight slot while verification runs (track CE),
    so a parallel burst cannot guess past the
    in-flight caps."""
    if not row_id:
        return
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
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
    stamp = reauth_limiter._ops_reauth_moment(now)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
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
    stamp = reauth_limiter._ops_reauth_moment(now)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        return reauth_limiter._purge_ops_reauth_rows(conn, stamp)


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
    stamp = reauth_limiter._ops_reauth_moment(now)
    scope = ""
    params = [reauth_limiter.OPS_REAUTH_RESERVATION_LEASE_SECONDS, stamp]
    if started_before is not None:
        scope = (" AND (reserved_since = 0 "
                 "OR reserved_since < ?)")
        params.append(started_before)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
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
    stamp = reauth_limiter._ops_reauth_moment(now)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        reauth_limiter._purge_ops_reauth_rows(conn, stamp)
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
    stamp = reauth_limiter._ops_reauth_moment(now)
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        reauth_limiter._purge_ops_reauth_rows(conn, stamp)
        counts = conn.execute(
            "SELECT "
            "SUM(user_id = ? AND reserved = 1), "
            "SUM(ip_key = ? AND reserved = 1), "
            "SUM(reserved = 1) "
            "FROM ops_reauth_failures WHERE pool = ?",
            (user_id, ip_key or "", pool)).fetchone()
    if (counts[0] or 0) >= reauth_limiter.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT:
        return "admin"
    if ip_key and (counts[1] or 0) >= \
            reauth_limiter.OPS_REAUTH_INFLIGHT_IP_LIMIT:
        return "ip"
    if (counts[2] or 0) >= \
            reauth_limiter.OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT:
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
    with reauth_limiter._connect(db_path) as conn:
        reauth_limiter._ensure_sighting_tables(conn)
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
