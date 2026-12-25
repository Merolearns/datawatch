"""Beta acceptance schema leaf (track RP).

Extracted verbatim from support_schema.py: the beta terms
acceptance tables (track DP), created by init_beta_tables at
the exact original position inside support_schema._connect,
after the support tables, their migrations, and the fallback
counter table. Both statements are CREATE TABLE IF NOT
EXISTS, so repeat calls are idempotent and the statement
order is unchanged. support_schema re-exports
init_beta_tables identically and calls it through this
module object, so patching support_schema_beta governs the
_connect path; patching the support_schema re-export binding
does not. This module never imports support_schema.
"""


def init_beta_tables(conn):
    # Beta terms acceptance (track DP): recorded per account
    # with version, time, and a hashed client address. New
    # web accounts are marked required; accounts that predate
    # the gate have no required row and are grandfathered.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_acceptances (
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL,
            accepted_at TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            terms_hash TEXT NOT NULL DEFAULT '',
            method TEXT NOT NULL DEFAULT '',
            ua_hash TEXT NOT NULL DEFAULT '', 
            PRIMARY KEY (user_id, version)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_acceptance_required (
            user_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            required_at TEXT NOT NULL
        )
        """
    )
