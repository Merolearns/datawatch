"""Trust and control routes: contract edit/versions/clone/delete, retention,
account management (password, export, delete), and the legal pages.

Authorization is owner-based: every dataset route checks datasets.user_id
against the session user. Workspaces exist in the schema as a readiness
step only; nothing here grants access through membership.
"""

from flask import abort, render_template, session

import contract_diff
import store
import trust_account_routes
import trust_clone_routes
import trust_dataset_routes
import trust_edit_routes
from trust_helpers import (  # noqa: F401  (re-exported for existing callers)
    SESSION_USER_KEYS,
    _parse_bounded_int,
    send_reset_email,
    send_verification_email,
    stamp_session,
    validate_session,
)

# Account/legal routes live in trust_account_routes (track HE); re-exported
# register function for existing callers. Patch trust_account_routes names.
register_account_routes = trust_account_routes.register

# Clone route lives in trust_clone_routes (track JV); re-exported register
# function for existing callers. Patch trust_clone_routes names.
register_clone_routes = trust_clone_routes.register

# Delete/retention routes live in trust_dataset_routes (track PM);
# re-exported register function for existing callers. Patch
# trust_dataset_routes names.
register_dataset_routes = trust_dataset_routes.register

# Edit route lives in trust_edit_routes (track QR); re-exported register
# function for existing callers. Patch trust_edit_routes names.
register_edit_routes = trust_edit_routes.register


def register_routes(
    app, db_path, login_required, parse_contract_form, render_dataset,
    confirm_limiter, rule_rows=None, builder_rule_prefill=None,
    list_rows=None, builder_list_prefill=None, builder_prefill=None
):
    # confirm_limiter is an app.LoginRateLimiter keyed by user id: 5 wrong
    # current-password confirmations in 15 minutes lock both account forms.
    # Like the login limiter it is in-memory and per-process, which is sound
    # only because production runs a single gunicorn worker.
    def owned(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        return dataset

    trust_edit_routes.register(
        app, db_path, login_required, parse_contract_form, owned,
        rule_rows=rule_rows, builder_rule_prefill=builder_rule_prefill,
        list_rows=list_rows, builder_list_prefill=builder_list_prefill,
        builder_prefill=builder_prefill)

    @app.route("/datasets/<int:dataset_id>/versions/<int:version_no>")
    @login_required
    def dataset_version_diff(dataset_id, version_no):
        dataset = owned(dataset_id)
        versions = store.list_contract_versions(
            db_path, dataset_id, session["user_id"]
        )
        by_no = {v["version_no"]: v for v in versions or []}
        version = by_no.get(version_no)
        if version is None:
            abort(404)
        previous = by_no.get(version_no - 1)
        diff = (
            contract_diff.contract_diff(previous["contract"], version["contract"])
            if previous
            else None
        )
        return render_template(
            "version_diff.html",
            dataset=dataset,
            version=version,
            previous=previous,
            diff=diff,
        )

    trust_clone_routes.register(
        app, db_path, login_required, render_dataset, owned)

    trust_dataset_routes.register(
        app, db_path, login_required, render_dataset, owned)

    trust_account_routes.register(
        app, db_path, login_required, confirm_limiter)
