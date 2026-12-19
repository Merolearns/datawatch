"""Track EW pins: acknowledgement routes live in ack_routes.

Before the extraction the group-rename, warning acknowledgement,
backfill review, and archive routes sat inside the create_app
closure in app.py. These pins prove the move to ack_routes.py
preserved the route map exactly: same URLs, methods, and bare
endpoint names, same total rule count as the pre-extraction
baseline (110), views really from ack_routes, and login_required
is one canonical object in auth re-exported by app.
"""

import ack_routes
import app as app_module
import auth
from app import create_app

ACK_ROUTES = {
    ("/datasets/<int:dataset_id>/group-renames", ("POST",),
     "dataset_accept_group_rename"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements",
     ("POST",), "dataset_acknowledge_warning"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/revoke", ("POST",),
     "dataset_revoke_acknowledgement"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/ceiling", ("POST",),
     "dataset_raise_acknowledgement_ceiling"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/renew", ("POST",),
     "dataset_renew_acknowledgement"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/deviation-bound", ("POST",),
     "dataset_raise_acknowledgement_deviation_bound"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/materiality", ("POST",),
     "dataset_set_acknowledgement_materiality"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/aggregate-cap", ("POST",),
     "dataset_set_ack_aggregate_cap"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/aggregate-deviation-cap", ("POST",),
     "dataset_set_ack_aggregate_deviation_cap"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/backfill-confirm", ("POST",),
     "dataset_confirm_backfill"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/backfill-adjust", ("POST",),
     "dataset_adjust_backfill"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/backfill-rollback", ("POST",),
     "dataset_rollback_backfill"),
    ("/datasets/<int:dataset_id>/warning-acknowledgements"
     "/<int:ack_id>/review-snooze", ("POST",),
     "dataset_snooze_review"),
    ("/datasets/<int:dataset_id>/archive", ("POST",),
     "dataset_archive"),
    ("/datasets/<int:dataset_id>/unarchive", ("POST",),
     "dataset_unarchive"),
}


def _rules(app):
    return {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }


def test_ack_routes_preserved_exactly(tmp_path):
    app = create_app(str(tmp_path / "ew.db"))
    assert ACK_ROUTES <= _rules(app)


def test_no_prefixed_ack_endpoints(tmp_path):
    app = create_app(str(tmp_path / "ew.db"))
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert not any(
        name.startswith("ack_routes.") for name in endpoints)


def test_total_rule_count_unchanged(tmp_path):
    app = create_app(str(tmp_path / "ew.db"))
    assert len(list(app.url_map.iter_rules())) == 110


def test_views_and_login_required_identity(tmp_path):
    app = create_app(str(tmp_path / "ew.db"))
    review = {
        "dataset_confirm_backfill", "dataset_adjust_backfill",
        "dataset_rollback_backfill", "dataset_snooze_review",
        "dataset_archive", "dataset_unarchive",
    }
    actions = {
        "dataset_revoke_acknowledgement",
        "dataset_raise_acknowledgement_ceiling",
        "dataset_renew_acknowledgement",
        "dataset_raise_acknowledgement_deviation_bound",
        "dataset_set_acknowledgement_materiality",
    }
    for _rule, _methods, endpoint in ACK_ROUTES:
        view = app.view_functions[endpoint]
        expected = (
            "ack_review_routes" if endpoint in review
            else "ack_action_routes" if endpoint in actions
            else "ack_routes"
        )
        assert view.__module__ == expected, endpoint
    assert app_module.login_required is auth.login_required
    assert ack_routes.login_required is auth.login_required
