"""Track NS pins: the Shopify template group lives in
checker_templates_shopify; checker_templates_core re-exports it.
"""

import copy
import pickle
import subprocess
import sys

import checker
import checker_templates
import checker_templates_core as core
import checker_templates_shopify as leaf

MOVED = ("TF", "_shopify_checks", "SHOPIFY_TEMPLATES")


def test_moved_names_identity():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(core, name)
    for name in ("TF", "_shopify_checks"):
        assert getattr(leaf, name) is getattr(checker_templates, name)
    assert leaf._shopify_checks is checker._shopify_checks
    assert leaf.TF is checker.TF
    assert core.CORE_TEMPLATES["shopify-products"] is (
        leaf.SHOPIFY_TEMPLATES["shopify-products"]
    )
    assert leaf._shopify_checks.__module__ == "checker_templates_shopify"


def test_leaf_isolation():
    code = (
        "import sys; import checker_templates_shopify; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker_templates_core' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.stdout.strip() == "isolated", out.stderr


def test_registry_deep_equality_and_order():
    groups = {}
    groups.update(core.SHOPIFY_TEMPLATES)
    groups.update(
        {k: v for k, v in core.CORE_TEMPLATES.items()
         if k not in core.SHOPIFY_TEMPLATES}
    )
    groups.update(core.WOOCOMMERCE_TEMPLATES)
    entry = checker_templates.TEMPLATES["shopify-products"]
    assert entry is groups["shopify-products"]
    plain = copy.deepcopy(
        {k: v for k, v in entry.items() if k != "checks"}
    )
    assert plain == copy.deepcopy(
        {k: v for k, v in groups["shopify-products"].items()
         if k != "checks"}
    )
    keys = list(checker_templates.TEMPLATES)
    assert keys[0] == "shopify-products"
    assert len(keys) == 14


def test_shopify_checks_round_trip():
    rows = [
        {"Title": "Widget", "URL handle": "widget"},
        {"Title": "", "URL handle": ""},
        {"Title": "", "URL handle": "widget-variant"},
    ]
    out, count = leaf._shopify_checks(rows)
    assert count == 3
    assert [v["rule"] for v in out] == ["shopify_title"]
    assert out[0]["row"] == 2


def test_pickle_by_leaf_and_old_path():
    assert pickle.loads(pickle.dumps(leaf._shopify_checks)) is (
        leaf._shopify_checks
    )
    old = b"cchecker_templates_core\n_shopify_checks\n."
    assert pickle.loads(old) is leaf._shopify_checks


def test_leaf_is_patch_target():
    original = leaf._violation
    seen = []

    def spy(*args):
        seen.append(args)
        return original(*args)

    leaf._violation = spy
    try:
        out, _ = leaf._shopify_checks([{"Title": "", "URL handle": ""}])
    finally:
        leaf._violation = original
    assert len(seen) == 1
    assert [v["rule"] for v in out] == ["shopify_title"]


def test_template_page_round_trip(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "ns.db"))
    client = app.test_client()
    resp = client.get("/check/shopify-products")
    assert resp.status_code == 200
    assert b"Shopify product import" in resp.data
