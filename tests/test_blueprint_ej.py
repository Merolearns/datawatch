"""Track EJ pins: admin ops routes live in a blueprint, unchanged.

Before the extraction the /admin/ops route group sat inside the
measurement hooks closure in app.py. These pins prove the move to
admin_ops.py preserved the route map exactly: same URLs, methods,
and bare endpoint names (no blueprint prefix), same total rule
count as the pre-extraction baseline (110), and the views really
come from the blueprint module.
"""

import admin_ops
from app import create_app

OPS_ROUTES = {
    ("/admin/ops", ("GET",), "ops_note"),
    ("/admin/ops/reset-mail-circuit", ("POST",),
     "ops_reset_mail_circuit"),
    ("/admin/ops/snooze", ("POST",), "ops_snooze"),
    ("/admin/ops/correct-since", ("POST",), "ops_correct_since"),
}


def _rules(app):
    return {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }


def test_ops_routes_preserved_exactly(tmp_path):
    app = create_app(str(tmp_path / "ej.db"))
    assert OPS_ROUTES <= _rules(app)


def test_no_prefixed_ops_endpoints(tmp_path):
    app = create_app(str(tmp_path / "ej.db"))
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert not any(name.startswith("admin_ops.") for name in endpoints)
    assert {"ops_note", "ops_reset_mail_circuit", "ops_snooze",
            "ops_correct_since"} <= endpoints


def test_route_map_total_matches_baseline(tmp_path):
    app = create_app(str(tmp_path / "ej.db"))
    assert len(list(app.url_map.iter_rules())) == 110


def test_ops_views_come_from_blueprint_module(tmp_path):
    app = create_app(str(tmp_path / "ej.db"))
    # Track GZ: the ops note page moved to admin_ops_note.
    assert app.view_functions["ops_note"].__module__ == "admin_ops_note"
    # Track GJ: the three POST actions moved to admin_ops_actions.
    for endpoint in ("ops_reset_mail_circuit", "ops_snooze",
                     "ops_correct_since"):
        assert (app.view_functions[endpoint].__module__
                == "admin_ops_actions")
    assert admin_ops.bp.name == "admin_ops"
