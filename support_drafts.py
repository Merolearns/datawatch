"""Support draft parking and restore (track EO).

Extracted verbatim from support_routes.py (draft versions,
discard/undo, displaced-text parking, carry rescue, restore
focus flash, draft previews and listings) with no behavior
change. support_routes.py re-exports every moved name so
existing callers are unchanged; routes stay in
support_routes.py. The secret-redaction patterns and the UTC
clock helper moved with the slice because draft parking
redacts before storage; support_routes re-exports those too.
purge_expired_drafts moved to support_draft_purge.py in
track SQ, binding the support schema connection from
support_schema; support_routes re-exports it. Draft display and
listing helpers moved to support_draft_display.py in
track HI and are re-exported here. Draft parking storage
moved to support_draft_parking.py in track JB and is
re-exported here; displaced-text carry rescue moved to
support_draft_carry.py in track SR and is re-exported here.
"""

# Draft display and listing helpers live in
# support_draft_display.py (track HI); re-exported here so
# every existing caller is unchanged. Patch
# support_draft_display for the moved names.
from support_draft_display import (  # noqa: F401
    DRAFT_LABEL_PREVIEW_CHARS,
    DRAFT_MAX_AGE_DAYS,
    DRAFT_PREVIEW_CHARS,
    DRAFT_PREVIEW_LINES,
    DRAFT_SOURCES,
    DRAFT_UNDO_MINUTES,
    _annotate_draft,
    _discarded_drafts,
    _draft_label_preview,
    _draft_label_time,
    _draft_preview,
    _flash_restore_focus,
    _form_draft_id,
    _now,
    _operator_drafts,
    _pop_restore_focus,
)

# Draft parking storage lives in support_draft_parking.py
# (track JB); re-exported here so every existing caller is
# unchanged. Patch support_draft_parking for moved names.
from support_draft_parking import (  # noqa: F401
    DRAFT_DISCARDED_CAP,
    DRAFT_VERSION_CAP,
    MAX_BODY,
    _SECRET_PATTERNS,
    _cap_discarded,
    _clear_draft,
    _discard_draft,
    _draft_versions_left,
    _next_draft_stamp,
    _save_draft,
    _undiscard_draft,
    redact_secrets,
)

# Displaced-text carry rescue lives in
# support_draft_carry.py (track SR); re-exported here so
# every existing caller is unchanged. Patch
# support_draft_carry for the moved names.
from support_draft_carry import (  # noqa: F401
    DRAFT_SOURCE_CODES,
    MAX_EXTRA_CARRY,
    _count_source_fallback,
    _park_both_kinds,
    _park_displaced,
)

