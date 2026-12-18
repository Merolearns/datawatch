"""Track IW pins: XLSX parsing lives in xlsx_parsers, parsers and
engine re-export every name identically."""

import datetime
import io
import subprocess
import sys

import engine
import parsers
import xlsx_parsers

NAMES = [
    "XLSX_CONTENT_TYPE",
    "XLSX_MAX_ENTRIES",
    "XLSX_MAX_UNCOMPRESSED",
    "XLSX_PARSE_DEADLINE",
    "check_xlsx_zip",
    "is_xlsx_bytes",
    "parse_xlsx_bytes",
    "xlsx_cell_text",
    "xlsx_sheet",
]


def _workbook(rows):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Orders"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_identity_across_modules():
    for name in NAMES:
        assert getattr(parsers, name) is getattr(xlsx_parsers, name)
        assert getattr(engine, name) is getattr(xlsx_parsers, name)
    assert xlsx_parsers.XLSX_MAX_ENTRIES == 1000
    assert xlsx_parsers.XLSX_PARSE_DEADLINE == 60


def test_leaf_imports_without_parsers_or_engine():
    code = (
        "import sys; import xlsx_parsers; "
        "assert 'parsers' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_parse_round_trip():
    data = _workbook(
        [
            ["order_id", "amount", "when", "paid"],
            [1, 2.5, datetime.date(2026, 12, 17), True],
            [2, 3, None, False],
        ]
    )
    assert xlsx_parsers.is_xlsx_bytes(data)
    assert not xlsx_parsers.is_xlsx_bytes(b"order_id,amount\n1,2\n")
    xlsx_parsers.check_xlsx_zip(data)
    header, rows = xlsx_parsers.parse_xlsx_bytes(data)
    assert header == ["order_id", "amount", "when", "paid"]
    assert rows[0] == {
        "order_id": "1",
        "amount": "2.5",
        "when": "2026-12-17",
        "paid": "true",
    }
    assert rows[1]["amount"] == "3"
    assert rows[1]["paid"] == "false"
    with xlsx_parsers.xlsx_sheet(data) as (title, raw_rows):
        assert title == "Orders"
        assert next(raw_rows)[0] == "order_id"


def test_cell_text_and_bad_zip():
    assert xlsx_parsers.xlsx_cell_text(None) == ""
    assert xlsx_parsers.xlsx_cell_text(4.0) == "4"
    assert xlsx_parsers.xlsx_cell_text(datetime.time(9, 30)) == "09:30:00"
    assert xlsx_parsers.xlsx_cell_text("  x ") == "x"
    try:
        xlsx_parsers.check_xlsx_zip(b"PK\x03\x04" + b"garbage" * 10)
    except ValueError as exc:
        assert "not a valid XLSX" in str(exc)
    else:
        raise AssertionError("bad zip accepted")
