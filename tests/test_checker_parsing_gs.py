"""Track GS pins: free checker parsing lives in checker_parsing."""

import subprocess
import sys

import pytest

import checker
import checker_parsing

NAMES = [
    "CheckError", "DELIMITERS", "MAX_COLUMNS", "MAX_RAW_WIDTH",
    "MAX_ROWS", "MAX_SCANNED_ROWS", "MAX_TEXT_CHARS", "_cell",
    "_table", "read_csv", "read_json", "read_paste", "read_upload",
    "read_xlsx",
]


def test_identity_across_checker_and_leaf():
    for name in NAMES:
        assert getattr(checker, name) is getattr(checker_parsing, name), name
    assert checker.MAX_ROWS == 2000
    assert checker.MAX_COLUMNS == 100
    assert checker.MAX_SCANNED_ROWS == 10_000
    assert checker.MAX_RAW_WIDTH == 1000
    assert checker.MAX_TEXT_CHARS == 5_000_000


def test_leaf_imports_without_checker():
    code = (
        "import sys; import checker_parsing; "
        "assert 'checker' not in sys.modules; "
        "assert checker_parsing.MAX_ROWS == 2000; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "ok"


def test_readers_round_trip():
    header, rows, info = checker.read_csv(b"id,name\n1,Ada\n2,Grace\n")
    assert header == ["id", "name"]
    assert rows == [["1", "Ada"], ["2", "Grace"]]
    assert "comma-delimited" in info
    header, rows, info, filename = checker.read_paste('[{"id": 1}]')
    assert (header, rows, filename) == (["id"], [["1"]], "pasted.json")
    header, rows, _info = checker.read_upload("data.csv", b"a\n1\n")
    assert (header, rows) == (["a"], [["1"]])


def test_caps_and_errors_round_trip(monkeypatch):
    monkeypatch.setattr(checker_parsing, "MAX_ROWS", 1)
    with pytest.raises(checker.CheckError, match="up to 1 data rows"):
        checker.read_csv(b"a\n1\n2\n")
    with pytest.raises(checker.CheckError, match="not accepted"):
        checker.read_upload("data.xls", b"a\n1\n")
    with pytest.raises(checker.CheckError, match="empty"):
        checker.read_paste("")
