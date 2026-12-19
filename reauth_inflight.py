"""Ops step-up re-auth in-flight reads (track LZ).

Extracted verbatim from reauth.py: the two read-only
in-flight queries, ops_reauth_inflight (live check
count and oldest age, for the ops page) and
ops_reauth_inflight_scope (which in-flight cap is
full, so a busy refusal can name the scope). reauth
re-exports both names so existing callers are
unchanged; patch these names here (reauth_inflight),
not in reauth or store. Leaf module: imports
reauth_limiter and the standard library only.
"""

import reauth_limiter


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
