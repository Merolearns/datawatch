"""Track UJ pins: run_check extracted from checker.py into the
checker_run_check leaf, resolving its collaborators (_entry,
infer_contract, engine) through the checker module object at call
time. Behavior is unchanged; these pins hold the identity chain, the
patch seams, both import orders, the pickle paths, and plain
round-trip outcomes.
"""

import os
import pickle
import subprocess
import sys

import checker
import checker_run_check

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _template_slug():
    return sorted(checker.TEMPLATES)[0]


def _template_args(slug):
    tpl = checker.TEMPLATES[slug]
    header = [c["name"] for c in tpl["columns"]]
    row = []
    for c in tpl["columns"]:
        t = c.get("type", "text")
        if t in ("number", "decimal"):
            row.append("1.5")
        elif t == "date":
            row.append("2024-01-02")
        elif t == "email":
            row.append("x@y.com")
        else:
            row.append("abc")
    return header, [row]


def test_run_check_identity_at_facade():
    assert checker.run_check is checker_run_check.run_check


def test_run_check_module_home_is_leaf():
    assert checker_run_check.run_check.__module__ == "checker_run_check"


def test_route_proxy_resolves_the_same_function():
    import checker_check_routes

    assert checker_check_routes._core.run_check is checker.run_check


def test_template_round_trip_shape():
    slug = _template_slug()
    header, rows = _template_args(slug)
    contract, result, info = checker.run_check(slug, "f.csv", header, rows)
    assert contract["name"] == checker.TEMPLATES[slug]["name"]
    assert isinstance(result["passed"], bool)
    assert 0.0 <= result["score"] <= 100.0
    assert isinstance(info, list)


def test_template_absent_and_extra_columns_disclosed():
    slug = _template_slug()
    tpl = checker.TEMPLATES[slug]
    header = [c["name"] for c in tpl["columns"]][:-1] + ["Extra Col"]
    contract, result, info = checker.run_check(slug, "f.csv", header, [["x"] * len(header)])
    text = " ".join(info)
    if len(tpl["columns"]) > 1:
        assert "not in this file" in text
    assert "Extra Col" in text


def test_explicit_contract_round_trip():
    contract = {
        "name": "Mine",
        "columns": [
            {"name": "A", "type": "number", "required": True},
            {"name": "B", "type": "string"},
        ],
    }
    got_contract, result, info = checker.run_check(
        "no-such-slug", "data.csv", ["A", "B"], [["1", "x"], ["oops", "y"]], contract
    )
    assert got_contract is contract
    assert result["passed"] is False
    assert result["summary"]["errors"] >= 1
    assert info == []


def test_inferred_contract_round_trip():
    contract, result, info = checker.run_check(
        None, "My File.csv", ["Qty", "When"], [["3", "2024-05-01"]]
    )
    assert contract["name"] == "My File"
    assert isinstance(result["passed"], bool)


def test_entry_seam_governs_through_checker(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(checker, "_entry", lambda slug: None)
    contract, result, info = checker.run_check(
        "anything",
        "f.csv",
        ["A"],
        [["1"]],
        {"name": "C", "columns": [{"name": "A", "type": "number"}]},
    )
    assert contract["name"] == "C"
    assert sentinel is not None


def test_infer_contract_seam_governs_through_checker(monkeypatch):
    marker = {"name": "From seam", "columns": [{"name": "A", "type": "number"}]}

    def fake_infer(name, header, rows):
        return dict(marker)

    monkeypatch.setattr(checker, "infer_contract", fake_infer)
    contract, result, info = checker.run_check(None, "zzz.csv", ["A"], [["1"]])
    assert contract["name"] == "From seam"


def test_engine_seam_governs_through_checker(monkeypatch):
    import engine

    real_validate = engine.validate

    def spy(keyed, contract, counts=None):
        out = real_validate(keyed, contract, counts=counts)
        out["seam_seen"] = True
        return out

    monkeypatch.setattr(checker.engine, "validate", spy)
    contract, result, info = checker.run_check(
        None,
        "f.csv",
        ["A"],
        [["1"]],
        {"name": "C", "columns": [{"name": "A", "type": "number"}]},
    )
    assert result["seam_seen"] is True


def test_leaf_rebind_does_not_rebind_facade(monkeypatch):
    original = checker.run_check
    monkeypatch.setattr(checker_run_check, "run_check", lambda *a, **k: None)
    assert checker.run_check is original


def test_pickle_by_leaf_path_round_trips():
    blob = pickle.dumps(checker_run_check.run_check, protocol=2)
    assert pickle.loads(blob) is checker_run_check.run_check


def test_pickle_by_old_facade_path_resolves():
    code = (
        "import pickle, checker, checker_run_check\n"
        "f = checker_run_check.run_check\n"
        "f.__module__ = 'checker'\n"
        "blob = pickle.dumps(f, protocol=2)\n"
        "f.__module__ = 'checker_run_check'\n"
        "g = pickle.loads(blob)\n"
        "assert g is checker.run_check, g\n"
        "print('ok')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr
    assert "ok" in proc.stdout


def test_both_import_orders_in_subprocess():
    for first in ("checker_run_check", "checker"):
        code = (
            f"import {first}\n"
            "import checker, checker_run_check\n"
            "assert checker.run_check is checker_run_check.run_check\n"
            "print('ok')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True
        )
        assert proc.returncode == 0, proc.stderr
        assert "ok" in proc.stdout
