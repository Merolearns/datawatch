"""Track TH pins: Gusto row checks live in checker_templates_gusto.

checker_templates_items re-exports _gusto_checks so every caller
(backoffice, checker_templates, checker) sees the identical
function object; the shared helpers stay resident in
checker_templates_items and the leaf resolves them through that
module object at call time.
"""

import pickle
import subprocess
import sys

import checker_templates as templates
import checker_templates_backoffice as backoffice
import checker_templates_gusto as leaf
import checker_templates_items as items


def test_gusto_checks_reexport_identity():
    assert items._gusto_checks is leaf._gusto_checks
    assert backoffice._gusto_checks is leaf._gusto_checks
    assert templates._gusto_checks is leaf._gusto_checks


def test_gusto_checks_module_home():
    assert leaf._gusto_checks.__module__ == "checker_templates_gusto"
    assert items._gusto_checks.__module__ == "checker_templates_gusto"


def test_square_and_helpers_stay_resident():
    assert items._square_checks.__module__ == "checker_templates_items"
    for name in ("_violation", "_col", "_num", "_parses"):
        assert getattr(items, name).__module__ == (
            "checker_templates_items"
        ), name


def test_registry_entries_unchanged():
    assert list(items.ITEMS_TEMPLATES) == [
        "square-items",
        "gusto-team-members",
    ]
    entry = items.ITEMS_TEMPLATES["gusto-team-members"]
    assert entry["checks"] is leaf._gusto_checks
    assert entry is backoffice.BACKOFFICE_TEMPLATES["gusto-team-members"]
    assert entry is templates.TEMPLATES["gusto-team-members"]


def test_leaf_import_loads_no_backoffice():
    code = (
        "import sys; import checker_templates_gusto; "
        "assert 'checker_templates_backoffice' not in sys.modules; "
        "assert 'checker_templates' not in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.stdout.strip() == "ok", out.stderr


def test_both_import_orders_load():
    for first in ("checker_templates_gusto", "checker_templates_items"):
        code = (
            "import %s; import checker_templates_gusto, "
            "checker_templates_items; "
            "assert checker_templates_items._gusto_checks is "
            "checker_templates_gusto._gusto_checks; print('ok')" % first
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True
        )
        assert out.stdout.strip() == "ok", out.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._gusto_checks, protocol=2)
    assert pickle.loads(blob) is leaf._gusto_checks


def test_old_path_pickle_resolves_through_reexport():
    fn = leaf._gusto_checks
    original = fn.__module__
    fn.__module__ = "checker_templates_items"
    try:
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is fn


def test_gusto_round_trip_dates_and_duplicates():
    rows = [
        {"Start date": "01/15/2026", "Email": "A@x.com"},
        {"Start date": "2026/01/15", "Email": "a@x.com"},
        {"Start date": "15/01/2026", "Email": ""},
        {"Start date": "", "Email": "b@x.com"},
    ]
    out, checks = leaf._gusto_checks(rows)
    assert checks == 8
    assert [v["rule"] for v in out] == [
        "gusto_duplicate_email",
        "gusto_start_date",
    ]
    assert out[0]["row"] == 2
    assert out[0]["value"] == "a@x.com"
    assert out[1]["row"] == 3
    assert out[1]["message"] == (
        "Start date must be MM/DD/YYYY or YYYY/MM/DD"
    )


def test_gusto_out_parameter_and_empty():
    pre = []
    out, checks = leaf._gusto_checks([], out=pre)
    assert out is pre
    assert checks == 0
    out, checks = leaf._gusto_checks(
        [{"Start date": "02/29/2024", "Email": "x@y.z"}]
    )
    assert out == []
    assert checks == 2


def test_items_violation_patch_governs_leaf(monkeypatch):
    sentinel = {"sentinel": True}
    monkeypatch.setattr(items, "_violation", lambda *args: sentinel)
    out, _ = leaf._gusto_checks([{"Start date": "nope", "Email": ""}])
    assert out == [sentinel]


def test_items_parses_patch_governs_leaf(monkeypatch):
    monkeypatch.setattr(items, "_parses", lambda value, fmt: True)
    out, _ = leaf._gusto_checks([{"Start date": "nope", "Email": ""}])
    assert out == []


def test_leaf_patch_does_not_rebind_resident(monkeypatch):
    monkeypatch.setattr(
        leaf, "_gusto_checks", lambda rows, out=None: ([], -1)
    )
    out, checks = items._gusto_checks(
        [{"Start date": "nope", "Email": ""}]
    )
    assert checks == 2
    assert len(out) == 1


def test_square_round_trip_unchanged():
    rows = [
        {
            "Price": "-3",
            "Item Name": "A",
            "Category": "C",
            "Description": "D",
        }
    ]
    out, checks = items._square_checks(rows)
    assert [v["rule"] for v in out] == ["square_price"]
    assert checks == 2
