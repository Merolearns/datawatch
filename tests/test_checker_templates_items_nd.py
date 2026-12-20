"""Track ND pins: Square and Gusto templates and the shared
template helpers live in checker_templates_items."""

import copy
import pickle
import subprocess
import sys

import pytest

import checker
import checker_templates
import checker_templates_backoffice as backoffice
import checker_templates_items as leaf
from app import create_app

MOVED = [
    "_violation", "_col", "_num", "_parses",
    "_square_checks", "_gusto_checks",
]
ITEM_KEYS = ["square-items", "gusto-team-members"]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(backoffice, name), name
        assert getattr(leaf, name) is getattr(checker_templates, name), name
        assert getattr(leaf, name) is getattr(checker, name), name
    for key in ITEM_KEYS:
        assert leaf.ITEMS_TEMPLATES[key] is backoffice.BACKOFFICE_TEMPLATES[key]
        assert leaf.ITEMS_TEMPLATES[key] is checker_templates.TEMPLATES[key]


def test_leaf_imports_without_backoffice_or_checker_templates():
    code = (
        "import sys; import checker_templates_items; "
        "assert 'checker_templates_backoffice' not in sys.modules; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates_items.ITEMS_TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "2"


def test_registry_deep_equality_and_order():
    templates = checker_templates.TEMPLATES
    assert len(templates) == 14
    assert list(templates)[-4:] == [
        "netsuite-journal", "klaviyo-list",
        "square-items", "gusto-team-members",
    ]
    assert list(backoffice.BACKOFFICE_TEMPLATES) == [
        "netsuite-journal", "klaviyo-list",
        "square-items", "gusto-team-members",
    ]
    for key in ITEM_KEYS:
        entry = templates[key]
        plain = copy.deepcopy(
            {k: v for k, v in entry.items() if k != "checks"}
        )
        assert plain == copy.deepcopy(
            {k: v for k, v in leaf.ITEMS_TEMPLATES[key].items()
             if k != "checks"}
        )
        assert entry["checks"] is getattr(leaf, entry["checks"].__name__)
        assert entry["checks"] is getattr(backoffice, entry["checks"].__name__)


def test_moved_checks_and_helpers_round_trip():
    out, _ = leaf._square_checks(
        [{"Item Name": "Widget", "Price": "-3"},
         {"Item Name": "Widget", "Price": "Variable",
          "Category": "Tools", "Description": "other"}]
    )
    rules = {v["rule"] for v in out}
    assert "square_price" in rules
    assert "square_variation_match" in rules
    out, _ = leaf._gusto_checks(
        [{"Email": "a@example.com", "Start date": "2026-13-40"},
         {"Email": "A@example.com", "Start date": "01/02/2026"}]
    )
    rules = {v["rule"] for v in out}
    assert "gusto_start_date" in rules
    assert "gusto_duplicate_email" in rules
    assert leaf._violation(1, "A", "r", "m", "v") == {
        "row": 1, "column": "A", "rule": "r", "severity": "error",
        "message": "m", "value": "v",
    }
    assert leaf._col("Name", required=True)["required"] is True
    assert leaf._num("2.5") == 2.5
    assert leaf._num("nope") is None
    assert leaf._parses("2026-01-02", "%Y-%m-%d") is True
    assert leaf._parses("nope", "%Y-%m-%d") is False


def test_pickle_by_leaf_path_and_old_path():
    assert pickle.loads(pickle.dumps(leaf._square_checks)) is (
        leaf._square_checks
    )
    assert pickle.loads(pickle.dumps(backoffice._gusto_checks)) is (
        leaf._gusto_checks
    )
    for name in MOVED:
        old = f"cchecker_templates_backoffice\n{name}\n.".encode()
        assert pickle.loads(old) is getattr(leaf, name), name


def test_patch_on_leaf_reaches_moved_checks(monkeypatch):
    rows = [{"Item Name": "Widget", "Price": "5"}]
    out, _ = leaf._square_checks(rows)
    assert out == []
    monkeypatch.setattr(leaf, "_num", lambda value: None)
    out, _ = leaf._square_checks(rows)
    assert [v["rule"] for v in out] == ["square_price"]


def test_import_order_permutations_keep_identity():
    snippets = [
        "import checker_templates_backoffice",
        "import checker_templates_accounting",
        "import checker_templates",
        "import checker",
    ]
    for first in snippets:
        code = (
            f"import sys; {first}; "
            "import checker_templates_items as items; "
            "import checker_templates_backoffice as bo; "
            "assert bo._square_checks is items._square_checks; "
            "assert bo._col is items._col; "
            "print('ok')"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True,
            check=True,
        )
        assert out.stdout.strip() == "ok", first


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "nd.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def test_template_page_round_trip(client):
    for key in ITEM_KEYS:
        page = client.get(f"/check/{key}")
        assert page.status_code == 200
    body = client.get("/check/square-items").get_data(as_text=True)
    assert "Square" in body
    body = client.get("/check/gusto-team-members").get_data(as_text=True)
    assert "Gusto" in body
