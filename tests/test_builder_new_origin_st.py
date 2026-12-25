"""Track ST pins: contract-origin resolution lives in builder_new_origin."""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import builder_new_origin
import builder_new_routes
import builder_routes
import checker
from builder_new_origin import resolve_contract_origin


def test_st_reexport_identity():
    assert (
        builder_new_routes.resolve_contract_origin
        is builder_new_origin.resolve_contract_origin
    )
    assert (
        builder_routes.builder_new_routes.resolve_contract_origin
        is builder_new_origin.resolve_contract_origin
    )


def test_st_module_home():
    assert (
        resolve_contract_origin.__module__ == "builder_new_origin"
    )
    # dataset_new itself stayed resident (track KK module-home pin).
    assert (
        builder_new_routes.dataset_new.__module__
        == "builder_new_routes"
    )


def test_st_checker_identity():
    assert builder_new_origin.checker is checker
    assert builder_new_routes.checker is checker


def test_st_leaf_isolation_subprocess():
    code = (
        "import sys; import builder_new_origin; "
        "assert 'builder_new_routes' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_st_pickle_by_leaf_path():
    blob = pickle.dumps(resolve_contract_origin, protocol=2)
    assert pickle.loads(blob) is resolve_contract_origin


def test_st_manual_default_round_trip():
    assert resolve_contract_origin({}) == (
        "manual", "", "full", "",
    )


def test_st_template_round_trip():
    form = {
        "contract_origin": "template",
        "template_slug": "shopify-products",
        "template_variant": "required",
        "example_slug": "payroll-hours",
    }
    assert resolve_contract_origin(form) == (
        "template", "shopify-products", "required", "",
    )


def test_st_template_unknown_slug_falls_back_manual():
    form = {
        "contract_origin": "template",
        "template_slug": "no-such-template",
        "template_variant": "required",
    }
    assert resolve_contract_origin(form) == (
        "manual", "", "full", "",
    )


def test_st_example_round_trip():
    form = {
        "contract_origin": "example",
        "example_slug": "monthly-sales-export",
        "template_slug": "shopify-products",
        "template_variant": "required",
    }
    assert resolve_contract_origin(form) == (
        "example", "", "full", "monthly-sales-export",
    )


def test_st_inferred_round_trip():
    form = {
        "contract_origin": "inferred",
        "template_slug": "shopify-products",
        "example_slug": "payroll-hours",
        "template_variant": "required",
    }
    assert resolve_contract_origin(form) == (
        "inferred", "", "full", "",
    )


def test_st_bad_variant_clamped():
    form = {
        "contract_origin": "template",
        "template_slug": "hubspot-contacts",
        "template_variant": "bogus",
    }
    assert resolve_contract_origin(form) == (
        "template", "hubspot-contacts", "full", "",
    )


def test_st_view_resolves_resident_binding():
    # dataset_new looks the name up in its own module globals
    # at call time, so the resident binding is the view seam.
    globals_ = builder_new_routes.dataset_new.__globals__
    assert (
        globals_["resolve_contract_origin"]
        is builder_new_origin.resolve_contract_origin
    )


def test_st_patch_resident_governs_view(monkeypatch):
    def fake(form):
        return ("manual", "", "full", "")

    monkeypatch.setattr(
        builder_new_routes, "resolve_contract_origin", fake)
    globals_ = builder_new_routes.dataset_new.__globals__
    assert globals_["resolve_contract_origin"] is fake


def test_st_patch_leaf_does_not_rebind_resident(monkeypatch):
    def fake(form):
        return ("manual", "", "full", "")

    monkeypatch.setattr(
        builder_new_origin, "resolve_contract_origin", fake)
    assert (
        builder_new_routes.resolve_contract_origin
        is resolve_contract_origin
    )
