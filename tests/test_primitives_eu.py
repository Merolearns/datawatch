"""Track EU: generic primitives extracted to a leaf module."""

import ast
from decimal import Decimal
from pathlib import Path

import cross_rules
import engine
import primitives

NAMES = [
    "_ISO_DATE", "_SLASH_DATE", "_comparable", "_decimal",
    "_decimal_sum", "_exact_decimal", "_semantic_number",
    "_show_decimal", "_show_rule_number", "_violation",
    "parse_date", "type_is_valid",
]


def test_reexport_identity():
    for name in NAMES:
        assert getattr(engine, name) is getattr(
            primitives, name), name
        assert getattr(cross_rules, name) is getattr(
            primitives, name), name


def test_leaf_imports_stdlib_only():
    tree = ast.parse(
        Path(primitives.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0]
                            for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {
        "datetime", "math", "re", "contextlib", "decimal",
    }


def test_round_trip_through_engine():
    parsed, ambiguous = engine.parse_date("2026-03-04")
    assert parsed.isoformat() == "2026-03-04"
    assert ambiguous is False
    assert engine.parse_date("03/04/2026") == (None, True)
    assert engine.type_is_valid("42", "integer")
    assert not engine.type_is_valid("4.2", "integer")
    assert engine._semantic_number("0.0") == (
        "number", "0")
    violation = engine._violation(
        1, "total", "sum_equals", "off", "9",
        deviation=Decimal("-1.50"),
        expected=Decimal("10.50"))
    assert violation["deviation"] == "-1.5"
    assert violation["expected"] == "10.5"


def test_exact_decimal_context_restored():
    with engine._exact_decimal(Decimal("1.10")):
        pass
    total = engine._decimal_sum(
        [Decimal("0.10"), Decimal("0.20")])
    assert engine._show_decimal(total) == "0.3"
    assert engine._show_rule_number(1234567) == "1,234,567"
