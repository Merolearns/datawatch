"""Track MZ pins: the Shopify, HubSpot, QuickBooks Online journal,
and WooCommerce vendor templates live in checker_templates_core."""

import copy
import pickle
import subprocess
import sys

import pytest

import checker
import checker_templates
import checker_templates_core as leaf
from app import create_app

MOVED = [
    "TF", "_shopify_checks", "_journal_checks",
    "_WOO_TYPES", "_woocommerce_checks",
]
GROUP_KEYS = [
    "shopify-products", "hubspot-contacts", "quickbooks-journal",
    "woocommerce-products",
]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(checker_templates, name), name
        assert getattr(leaf, name) is getattr(checker, name), name
    import checker_templates_backoffice as backoffice

    for helper in ("_col", "_num", "_violation"):
        assert getattr(leaf, helper) is getattr(backoffice, helper), helper
        assert getattr(leaf, helper) is getattr(
            checker_templates, helper
        ), helper


def test_leaf_imports_without_checker_templates():
    code = (
        "import sys; import checker_templates_core; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates_core.CORE_TEMPLATES), "
        "len(checker_templates_core.WOOCOMMERCE_TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "3 1"


def test_registry_deep_equality_and_order():
    templates = checker_templates.TEMPLATES
    assert len(templates) == 14
    assert list(templates)[0:3] == GROUP_KEYS[0:3]
    assert list(templates)[6] == "woocommerce-products"
    groups = dict(leaf.CORE_TEMPLATES)
    groups.update(leaf.WOOCOMMERCE_TEMPLATES)
    for key in GROUP_KEYS:
        entry = templates[key]
        assert entry is groups[key]
        plain = copy.deepcopy(
            {k: v for k, v in entry.items() if k != "checks"}
        )
        assert plain == copy.deepcopy(
            {k: v for k, v in groups[key].items() if k != "checks"}
        )
        checks = entry["checks"]
        if checks is not None:
            # Track NH moved the WooCommerce checks into
            # checker_templates_woo; core re-exports them.
            # Track NU moved the journal checks into
            # checker_templates_journal; core re-exports them.
            expected = (
                "checker_templates_woo"
                if key == "woocommerce-products"
                else "checker_templates_shopify"
                if key == "shopify-products"
                else "checker_templates_journal"
                if key == "quickbooks-journal"
                else leaf.__name__
            )
            assert checks.__module__ == expected
            assert checks is getattr(leaf, checks.__name__)


def test_moved_checks_round_trip():
    out, count = checker_templates._shopify_checks(
        [{"Title": "", "URL handle": ""},
         {"Title": "Shirt", "URL handle": ""}]
    )
    assert [v["rule"] for v in out] == ["shopify_title"]
    assert count == 2
    rows = [
        {"Journal No.": "1", "Journal Date": "2026-01-01",
         "Account Name": "Cash", "Debits": "10", "Credits": "",
         "Name": ""},
        {"Journal No.": "1", "Journal Date": "2026-01-01",
         "Account Name": "Sales", "Debits": "", "Credits": "5",
         "Name": ""},
    ]
    out, _ = checker_templates._journal_checks(rows)
    assert [v["rule"] for v in out] == ["journal_balance"]
    rows[1]["Credits"] = "10"
    out, _ = checker_templates._journal_checks(rows)
    assert out == []
    out, _ = checker_templates._woocommerce_checks(
        [{"Type": "variation", "Parent": "", "Stock": "abc"},
         {"Type": "weird", "Parent": "", "Stock": ""}]
    )
    assert [v["rule"] for v in out] == [
        "woocommerce_variation", "woocommerce_stock", "woocommerce_type",
    ]
    assert pickle.loads(pickle.dumps(leaf._shopify_checks)) is (
        leaf._shopify_checks
    )
    old_path = pickle.loads(b"cchecker_templates\n_journal_checks\n.")
    assert old_path is leaf._journal_checks


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "mz.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def test_template_page_round_trip(client):
    page = client.get("/check/shopify-products")
    assert page.status_code == 200
    assert "Shopify" in page.get_data(as_text=True)
    page = client.get("/check/woocommerce-products")
    assert page.status_code == 200
    assert "WooCommerce" in page.get_data(as_text=True)
    for key in GROUP_KEYS:
        assert client.get(f"/check/{key}").status_code == 200
