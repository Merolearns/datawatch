"""Reservation lifecycle for ops step-up re-auth (track PI).

Extracted verbatim from reauth.py: the record, heartbeat,
and release steps of a step-up attempt. Reserving a slot
before verification, extending its lease while the check
runs, and dropping it after a successful check all live
here. reauth re-exports every name here so existing
callers are unchanged; patch these functions here, not in
reauth. Collaborators are resolved through the
reauth_limiter module object at call time, exactly as
before, so patching reauth_limiter names still governs.
"""

import reauth_limiter  # noqa: F401  (module-object seam)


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
