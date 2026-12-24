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
(track RM) and are re-exported below. The carry-clear
salt body lives in support_inbox_salt.py (track RO);
the public name stays here as a thin wrapper, because
a pre-existing pin holds its module home on this module
(the track RM residency pin, the track RC wrapper
precedent). Patch support_inbox_salt for the salt body.
"""

from support_inbox_salt import (
    _carry_clear_salt as _salt_body,
)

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

    Thin wrapper over support_inbox_salt._carry_clear_salt;
    see that module for the salt semantics. The wrapper
    keeps this name's module home on support_inbox_core.
    """
    return _salt_body()
