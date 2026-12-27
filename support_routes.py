"""Support routes module (track EL).

Extracted verbatim from pilot.py (the in-product support route
group: user support thread, admin support inbox, drafts, notes,
fallback resets) with no behavior change: same URLs, methods, and
endpoint names (pilot.support, pilot.admin_support, and friends).
The only mechanical edits are route decorators replaced by the
explicit register() table at the bottom.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint endpoints
with the blueprint name and these routes predate the extraction:
their pilot.* endpoint names are part of the app route map
identity, pinned by tests/test_support_blueprint_el.py. There is
deliberately no Blueprint object here: the register() table is the
sole route definition, so nothing can drift or double-register.
pilot.py re-exports the moved names so existing callers are
unchanged. The user thread views moved to
support_user_routes.py (track HW) and are re-exported here
lazily, identically. Shared thread helpers moved to
support_helpers.py (track IK) and are re-exported here
identically. The support schema and _connect moved to
support_schema.py (track JN) and are re-exported here
identically. Registration order note: the support rules now register
after the remaining pilot rules instead of interleaved; no support
pattern overlaps a remaining pilot pattern (distinct literals and
int converters), so matching precedence is unchanged. The route
access guards moved to support_route_guards.py (track QP) and
are re-exported here identically. The register() table and the
lazy re-export surface moved to support_routes_register.py
(track VC) and are re-exported here identically.
"""

import support_drafts
import support_notes

# Track EO draft split: draft parking/restore lives in
# support_drafts.py; re-exported here so every existing
# caller is unchanged.
MAX_BODY = support_drafts.MAX_BODY
_SECRET_PATTERNS = support_drafts._SECRET_PATTERNS
redact_secrets = support_drafts.redact_secrets
_now = support_drafts._now
DRAFT_MAX_AGE_DAYS = support_drafts.DRAFT_MAX_AGE_DAYS
DRAFT_VERSION_CAP = support_drafts.DRAFT_VERSION_CAP
DRAFT_UNDO_MINUTES = support_drafts.DRAFT_UNDO_MINUTES
DRAFT_DISCARDED_CAP = support_drafts.DRAFT_DISCARDED_CAP
DRAFT_PREVIEW_CHARS = support_drafts.DRAFT_PREVIEW_CHARS
DRAFT_PREVIEW_LINES = support_drafts.DRAFT_PREVIEW_LINES
DRAFT_LABEL_PREVIEW_CHARS = support_drafts.DRAFT_LABEL_PREVIEW_CHARS
_next_draft_stamp = support_drafts._next_draft_stamp
_cap_discarded = support_drafts._cap_discarded
_save_draft = support_drafts._save_draft
_discard_draft = support_drafts._discard_draft
_undiscard_draft = support_drafts._undiscard_draft
_clear_draft = support_drafts._clear_draft
_draft_versions_left = support_drafts._draft_versions_left
_park_displaced = support_drafts._park_displaced
MAX_EXTRA_CARRY = support_drafts.MAX_EXTRA_CARRY
DRAFT_SOURCES = support_drafts.DRAFT_SOURCES
DRAFT_SOURCE_CODES = support_drafts.DRAFT_SOURCE_CODES
_count_source_fallback = support_drafts._count_source_fallback
_park_both_kinds = support_drafts._park_both_kinds
_form_draft_id = support_drafts._form_draft_id
_draft_preview = support_drafts._draft_preview
_draft_label_preview = support_drafts._draft_label_preview
_draft_label_time = support_drafts._draft_label_time
_flash_restore_focus = support_drafts._flash_restore_focus
_pop_restore_focus = support_drafts._pop_restore_focus
_annotate_draft = support_drafts._annotate_draft
_operator_drafts = support_drafts._operator_drafts
_discarded_drafts = support_drafts._discarded_drafts

# Track EQ notes split: operator notes and reset history
# live in support_notes.py; re-exported here so every
# existing caller is unchanged.
_notes = support_notes._notes
_annotate_notes = support_notes._annotate_notes
_admin_timezone = support_notes._admin_timezone
_reset_entry = support_notes._reset_entry
_source_fallback_stats = support_notes._source_fallback_stats

MAX_SUPPORT_PER_HOUR = 5
MAX_SUBJECT = 120
USER_PAGE_SIZE = 10
MAX_THREAD_NOTES = support_notes.MAX_THREAD_NOTES

# Track IK helpers split: shared thread helpers and their
# constants live in support_helpers.py; re-exported here so
# every existing caller is unchanged. Patch support_helpers
# for the moved names.
from support_helpers import (  # noqa: F401
    ADMIN_PAGE_SIZE,
    MAX_THREAD_REPLIES,
    _INJECTION_SHAPED,
    _cursor_sig,
    _events,
    _flag_injection_shaped,
    _insert_reply_capped,
    _page_args,
    _recent_support_writes,
    _snapshot_sig,
    _threads,
)

# Pilot success bar from the plan verdict: same contract on 3 or more


# Track JN schema split: support tables and migrations live in
# support_schema.py; re-exported here so every existing
# caller is unchanged. Patch support_schema for moved names.
from support_schema import (  # noqa: F401
    _canonical_connect,
    _connect,
)


# Track QP guards split: the database path helper and the
# login/admin guard decorators live in
# support_route_guards.py; re-exported here so every
# existing caller is unchanged. Patch support_route_guards
# for the moved names.
from support_route_guards import (  # noqa: F401
    _admin_required,
    _db,
    _login_required,
)


# Track SQ purge split: the expired-draft purge lives in
# support_draft_purge.py; re-exported here so every
# existing caller is unchanged. Patch support_draft_purge
# for the purge body.
from support_draft_purge import purge_expired_drafts  # noqa: F401



RESET_HISTORY_PAGE_SIZE = (
    support_notes.RESET_HISTORY_PAGE_SIZE)


# Track VC register split: the register() table, the lazy
# inbox/user name sets, and the resolver behind the module
# __getattr__ live in support_routes_register.py; re-exported
# here so every existing caller is unchanged. Patch
# support_routes_register for the moved bodies and name sets.
# Module __getattr__ and __dir__ only take effect on the module
# that defines them, so the two thin definitions below stay
# here and delegate to the leaf.
import support_routes_register as _register_module
from support_routes_register import (  # noqa: F401
    _INBOX_NAMES,
    _USER_NAMES,
    register,
)


def __getattr__(name):
    return _register_module.lazy_attr(name, __name__)


def __dir__():
    return _register_module.lazy_dir(globals())
