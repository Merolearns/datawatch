"""Track NH pins: the WooCommerce vendor template lives in
checker_templates_woo."""

import copy
import pickle
import subprocess
import sys

import pytest

import checker
import checker_templates
import checker_templates_core as core
import checker_templates_woo as leaf
from app import create_app

MOVED = ["_WOO_TYPES", "_woocommerce_checks", "WOOCOMMERCE_TEMPLATES"]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(core, name), name
        assert getattr(leaf, name) is getattr(checker_templates, name), name
    # checker re-exports the two underscore names but not the dict.
    for name in ("_WOO_TYPES", "_woocommerce_checks"):
        assert getattr(leaf, name) is getattr(checker, name), name
    import checker_templates_backoffice as backoffice

    for helper in ("_col", "_num", "_violation"):
        assert getattr(leaf, helper) is getattr(backoffice, helper), helper


def test_leaf_imports_without_checker_templates():
    code = (
        "import sys; import checker_templates_woo; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker_templates_core' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates_woo.WOOCOMMERCE_TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "1"


def test_registry_deep_equality_and_order():
    templates = checker_templates.TEMPLATES
    assert len(templates) == 14
    assert list(templates)[6] == "woocommerce-products"
    entry = templates["woocommerce-products"]
    assert entry is leaf.WOOCOMMERCE_TEMPLATES["woocommerce-products"]
    plain = copy.deepcopy(
        {k: v for k, v in entry.items() if k != "checks"}
    )
    assert plain == copy.deepcopy(
        {
            k: v
            for k, v in leaf.WOOCOMMERCE_TEMPLATES[
                "woocommerce-products"
            ].items()
            if k != "checks"
        }
    )
    checks = entry["checks"]
    assert checks is leaf._woocommerce_checks
    assert checks.__module__ == leaf.__name__


def test_moved_checks_round_trip():
    out, _ = checker_templates._woocommerce_checks(
        [{"Type": "variation", "Parent": "", "Stock": "abc"},
         {"Type": "weird", "Parent": "", "Stock": ""}]
    )
    assert [v["rule"] for v in out] == [
        "woocommerce_variation", "woocommerce_stock", "woocommerce_type",
    ]
    out, _ = leaf._woocommerce_checks(
        [{"Type": "simple", "Parent": "", "Stock": "5"}]
    )
    assert out == []
    assert pickle.loads(pickle.dumps(leaf._woocommerce_checks)) is (
        leaf._woocommerce_checks
    )
    old_path = pickle.loads(
        b"cchecker_templates_core\n_woocommerce_checks\n."
    )
    assert old_path is leaf._woocommerce_checks


def test_leaf_is_the_patch_target(monkeypatch):
    # The moved checks resolve their helpers in the leaf namespace,
    # so patching the leaf governs behavior; the leaf docstring
    # names checker_templates_woo as canonical for patching.
    rows = [{"Type": "simple", "Parent": "", "Stock": "5"}]
    out, _ = leaf._woocommerce_checks(rows)
    assert out == []
    monkeypatch.setattr(leaf, "_num", lambda value: None)
    out, _ = leaf._woocommerce_checks(rows)
    assert [v["rule"] for v in out] == ["woocommerce_stock"]


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "nh.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def test_template_page_round_trip(client):
    page = client.get("/check/woocommerce-products")
    assert page.status_code == 200
    assert "WooCommerce" in page.get_data(as_text=True)
