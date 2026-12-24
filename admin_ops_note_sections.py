"""Admin ops note section helpers (track JK).

Extracted from admin_ops_note.ops_note: each helper builds the note
lines for one section (mail, webhook backfill, signing overlap,
backups, previous secret) and returns them in order. admin_ops_note
re-exports every helper and extends its line list in the original
order, so the rendered note is unchanged. admin_ops_note_sections
is canonical: patch names here, not through admin_ops_note. The
backup section moved to admin_ops_note_backup (track MO) and is
re-exported here; patch _backup_lines there. The backfill section
moved to admin_ops_note_backfill (track MS) and is re-exported
here; patch _backfill_lines there. The overlap section
moved to admin_ops_note_overlap (track MW) and is re-exported
here; patch _overlap_lines there. The mail section
moved to admin_ops_note_mail (track NX) and is re-exported
here; patch _mail_lines there. The previous-secret section
moved to admin_ops_note_previous (track OJ) and is re-exported
here; patch _previous_secret_lines there.
"""

from admin_ops_note_mail import (  # noqa: F401  (re-exported; patch admin_ops_note_mail)
    _mail_lines,
)
from admin_ops_note_previous import (  # noqa: F401  (re-exported; patch admin_ops_note_previous)
    _previous_secret_lines,
)
from admin_ops_note_backup import (  # noqa: F401  (re-exported; patch admin_ops_note_backup)
    _backup_lines,
)
from admin_ops_note_backfill import (  # noqa: F401  (re-exported; patch admin_ops_note_backfill)
    _backfill_lines,
)
from admin_ops_note_overlap import (  # noqa: F401  (re-exported; patch admin_ops_note_overlap)
    _overlap_lines,
)
