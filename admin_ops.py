"""Admin ops blueprint module (track EJ).

Extracted verbatim from app.py (the /admin/ops route group that lived
inside the measurement hooks closure) with no behavior change: same
URLs, methods, and endpoint names. The only mechanical edits are
app.config -> current_app.config and route decorators replaced by
the explicit register() table at the bottom.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint endpoints
(admin_ops.ops_note) and these routes predate the extraction: their
bare endpoint names (ops_note) are part of the app route map
identity, pinned by tests/test_blueprint_ej.py. The Blueprint object
still names the group; if endpoint renaming ever becomes acceptable,
switch to register_blueprint and update the pins in the same change.

Track GZ: the ops note page itself lives in admin_ops_note.py;
re-exported here so every existing caller is unchanged. Patch
admin_ops_note, not this module.
"""

from flask import Blueprint

# Track GZ: ops note page; re-exported here so every existing
# caller is unchanged.
from admin_ops_note import ops_note  # noqa: F401  (re-exported)

# Track GJ: ops POST actions and the step-up re-auth gate live in
# admin_ops_actions.py; re-exported here so every existing caller
# is unchanged.
from admin_ops_actions import (  # noqa: F401  (re-exported)
    _ops_admin,
    _ops_reauth,
    _ops_retry_form,
    ops_correct_since,
    ops_reset_mail_circuit,
    ops_snooze,
)

bp = Blueprint("admin_ops", __name__)


def register(app):
    """Add the ops routes with their original bare endpoint names."""
    app.add_url_rule("/admin/ops", "ops_note", ops_note)
    app.add_url_rule("/admin/ops/reset-mail-circuit",
                     "ops_reset_mail_circuit",
                     ops_reset_mail_circuit, methods=["POST"])
    app.add_url_rule("/admin/ops/snooze", "ops_snooze",
                     ops_snooze, methods=["POST"])
    app.add_url_rule("/admin/ops/correct-since",
                     "ops_correct_since",
                     ops_correct_since, methods=["POST"])
