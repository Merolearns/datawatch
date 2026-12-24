"""Track PU pins: table shaping and the CSV/XLSX readers in checker_table.

checker_parsing keeps the caps and CheckError as their canonical home;
checker_table resolves them through the checker_parsing module object
at call time. These pins hold the re-export identity across the chain
leaf -> checker_parsing -> checker, the cap patch seams, both import
orders, pickle resolution in both directions, and parse round trips.
"""

import io
import pickle
import subprocess
import sys

import pytest

import checker
import checker_parsing
import checker_table
import engine


MOVED = ("_cell", "_table", "read_csv", "read_xlsx")


def test_moved_names_identical_across_chain():
    for name in MOVED:
        leaf = getattr(checker_table, name)
        assert getattr(checker_parsing, name) is leaf
        assert getattr(checker, name) is leaf
        assert leaf.__module__ == "checker_table"


def test_resident_names_stay_in_checker_parsing():
    for name in ("read_json", "read_upload", "read_paste"):
        fn = getattr(checker_parsing, name)
        assert fn.__module__ == "checker_parsing"
        assert getattr(checker, name) is fn


def test_check_error_identity():
    assert checker_parsing.CheckError is checker.CheckError
    with pytest.raises(checker_parsing.CheckError):
        checker_table.read_csv(b"")


def test_caps_stay_resident_with_values():
    assert checker_parsing.MAX_ROWS == 2000
    assert checker_parsing.MAX_COLUMNS == 100
    assert checker_parsing.MAX_SCANNED_ROWS == 10_000
    assert checker_parsing.MAX_RAW_WIDTH == 1000
    assert checker_parsing.MAX_TEXT_CHARS == 5_000_000
    assert checker_parsing.DELIMITERS is engine.DELIMITERS
    assert checker.MAX_ROWS is checker_parsing.MAX_ROWS


def test_cap_patch_on_checker_parsing_governs_leaf(monkeypatch):
    monkeypatch.setattr(checker_parsing, "MAX_ROWS", 1)
    with pytest.raises(checker_parsing.CheckError):
        checker_table.read_csv(b"a\n1\n2\n")
    with pytest.raises(checker_parsing.CheckError):
        checker_parsing.read_csv(b"a\n1\n2\n")


def test_text_cap_patch_governs_leaf(monkeypatch):
    monkeypatch.setattr(checker_parsing, "MAX_TEXT_CHARS", 3)
    with pytest.raises(checker_parsing.CheckError):
        checker_table.read_csv(b"abcd\n1\n")


def test_columns_and_raw_width_patches_govern(monkeypatch):
    monkeypatch.setattr(checker_parsing, "MAX_COLUMNS", 1)
    with pytest.raises(checker_parsing.CheckError):
        checker_table.read_csv(b"a,b\n1,2\n")
    monkeypatch.setattr(checker_parsing, "MAX_RAW_WIDTH", 2)
    with pytest.raises(checker_parsing.CheckError):
        checker_table._table([["a", "b", "c"]])


def test_row_cap_patch_governs_xlsx_reader(monkeypatch):
    data = _xlsx_bytes([["a"], [1], [2]])
    monkeypatch.setattr(checker_parsing, "MAX_ROWS", 1)
    with pytest.raises(checker_parsing.CheckError):
        checker_table.read_xlsx(data)


def _xlsx_bytes(rows):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_scanned_cap_patch_governs_xlsx_reader(monkeypatch):
    data = _xlsx_bytes([["a"], [1], [2]])
    monkeypatch.setattr(checker_parsing, "MAX_SCANNED_ROWS", 1)
    with pytest.raises(checker_parsing.CheckError):
        checker_table.read_xlsx(data)


def test_leaf_first_import_order():
    code = (
        "import checker_table, checker_parsing\n"
        "assert checker_table.read_csv is checker_parsing.read_csv\n"
        "assert checker_table._table is checker_parsing._table\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path():
    assert pickle.loads(pickle.dumps(checker_table.read_csv)) is (
        checker_table.read_csv
    )
    old = pickle.loads(b"cchecker_parsing\nread_csv\n.")
    assert old is checker_table.read_csv
    old_xlsx = pickle.loads(b"cchecker\nread_xlsx\n.")
    assert old_xlsx is checker_table.read_xlsx


def test_csv_round_trips():
    header, rows, info = checker_table.read_csv(b"a,b\n1,2\n")
    assert header == ["a", "b"]
    assert rows == [["1", "2"]]
    assert info == "Encoding UTF-8, comma-delimited"
    header, rows, info = checker_table.read_csv("a;b\n1,5;2\n".encode())
    assert rows == [["1.5", "2"]]
    assert "decimal commas normalized" in info
    header, rows, info = checker_table.read_csv(
        "a,b\n1,2\n".encode("utf-16")
    )
    assert rows == [["1", "2"]]
    assert info.startswith("Encoding UTF-16")
    header, rows, info = checker_table.read_csv(b"a,b\ncaf\xe9,2\n")
    assert rows == [["café", "2"]]
    assert "Windows-1252 (assumed)" in info


def test_xlsx_round_trip():
    data = _xlsx_bytes([["a", "b"], [1, 2.5], [True, None]])
    header, rows, info = checker_table.read_xlsx(data)
    assert header == ["a", "b"]
    assert rows == [["1", "2.5"], ["true", ""]]
    assert info == 'Sheet "Data" (first sheet only)'


def test_cell_and_table_round_trip():
    import datetime

    assert checker_table._cell(None) == ""
    assert checker_table._cell(True) == "true"
    assert checker_table._cell(2.0) == "2"
    assert checker_table._cell(datetime.date(2024, 3, 5)) == "2024-03-05"
    header, rows = checker_table._table([["h"], ["  x  "], []])
    assert header == ["h"]
    assert rows == [["x"]]
