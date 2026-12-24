"""Admin support inbox helpers (track FW).

Cursor and snapshot parsing, thread version and
stale-warning checks, and the carry-clear salt, split
verbatim from support_inbox.py with no behavior change.
support_inbox re-exports every moved name identically; patch this
module for internal calls. Shared support helpers stay in
support_routes.py and are imported from there.
The cursor and snapshot paging tokens live in
support_inbox_paging.py (track QX) and are re-exported
below. The thread version stamp and stale-warning checks
live in support_inbox_thread_version.py (track RK) and
are re-exported below. The final-reply insert and the
event recording live in support_inbox_writes.py
(track RM) and are re-exported below.
"""

import re
import secrets

from flask import session

from support_inbox_paging import (  # noqa: F401  (re-exported)
    _cursor_arg,
    _make_snapshot,
    _parse_cursor,
    _parse_snapshot,
    _snapshot_arg,
)

from support_inbox_thread_version import (  # noqa: F401  (re-exported)
    _stale_warning,
    _thread_version,
)

from support_inbox_writes import (  # noqa: F401  (re-exported)
    _insert_final_reply,
    _record_event,
)


def _carry_clear_salt():
    """Per-session salt for cross-tab clear hashes (CM).

    The storage signal carries only a hash of the
    cleared text; unsalted, a short paste could be
    guessed back from that hash by anyone who read it
    inside its brief lifetime. The salt lives in the
    signed session and is rendered only on the admin
    support page, so every tab of this session hashes
    alike while the signal alone reveals nothing
    guessable. A new sign-in mints a fresh salt.
    """
    salt = session.get("carry_clear_salt")
    if not isinstance(salt, str) or \
            not re.fullmatch(r"[0-9a-f]{32}", salt):
        salt = secrets.token_hex(16)
        session["carry_clear_salt"] = salt
    return salt
