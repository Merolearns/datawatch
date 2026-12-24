"""Ops step-up re-authentication (track EM store split phase 3).

Extracted verbatim from store.py; store re-exports every name
here so existing callers are unchanged. The limiter core
(constants, purge and moment helpers, locked / failures /
spray checks, and the shared sighting schema helper) lives in
reauth_limiter (track IC) and is re-exported here; patch those
names there, not here. The audit writers live in reauth_audit
(track HP) and are re-exported here; patch them there. The
in-flight read queries live in reauth_inflight (track LZ) and
are re-exported here; patch them there. The reservation
lifecycle (record, heartbeat, release) lives in
reauth_reservations (track PI) and is re-exported here;
patch those functions there. What remains here is the
settlement side: confirm, purge, settle, and reset.
"""

import reauth_limiter
from reauth_audit import (  # noqa: F401  (re-exported)
    audit_ops_reauth_failure,
    audit_ops_reauth_inflight_refusal,
    audit_ops_reauth_spray_lock,
)
from reauth_inflight import (  # noqa: F401  (re-exported)
    ops_reauth_inflight,
    ops_reauth_inflight_scope,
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
from reauth_reservations import (  # noqa: F401  (re-exported)
    heartbeat_ops_reauth_reservation,
    record_ops_reauth_failure,
    release_ops_reauth_attempt,
)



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
