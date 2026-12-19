"""Track LE pins: decimal-comma handling lives in decimal_commas."""

import subprocess
import sys

import decimal_commas
import engine
import parsers

NAMES = (
    "_DECIMAL_COMMA",
    "_PLAIN_NUMBER",
    "decimal_comma_columns",
    "normalize_decimal_commas",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(decimal_commas, name)
        assert getattr(parsers, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_imports_without_resident():
    code = (
        "import sys; import decimal_commas; "
        "assert 'parsers' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_decimal_comma_round_trip():
    header = ["item", "price", "note"]
    records = [
        ["a", "1.234,56", "x"],
        ["b", "2,50", "y"],
        ["c", "10", "z"],
    ]
    assert decimal_commas.decimal_comma_columns(header, records) == [1]
    changed = decimal_commas.normalize_decimal_commas(records, [1])
    assert changed == 2
    assert records[0][1] == "1234.56"
    assert records[1][1] == "2.50"
    assert records[2][1] == "10"


def test_parse_delimited_text_uses_leaf():
    text = "item;price\na;1.234,56\nb;2,50\n"
    header, rows, stored, info = parsers.parse_delimited_text(text)
    assert header == ["item", "price"]
    assert rows[0]["price"] == "1234.56"
    assert rows[1]["price"] == "2.50"
    assert "decimal commas normalized" in info
    assert "1.234,56" not in stored
