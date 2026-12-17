"""Track ER: delivery parsers extracted from engine into parsers.py."""

import engine
import parser_caps
import parsers

NAMES = [
    "DELIMITERS", "JSON_CONTENT_TYPES", "JSON_PARSE_DEADLINE",
    "JSON_PRECHECK_MIN_BYTES", "JSON_SEGMENT_TRIGGER", "MAX_CELL",
    "MAX_CELLS", "MAX_HEADER", "MAX_RAW_WIDTH", "MAX_ROWS",
    "MAX_SCANNED_ROWS", "MAX_TEXT", "XLSX_CONTENT_TYPE",
    "XLSX_MAX_ENTRIES", "XLSX_MAX_UNCOMPRESSED", "XLSX_PARSE_DEADLINE",
    "_DECIMAL_COMMA", "_JSON_TOKEN_RE", "_PLAIN_NUMBER",
    "_json_constant", "_json_exact_key_scan", "_json_key_precheck",
    "_json_object", "_json_text", "check_xlsx_zip", "content_hash",
    "csv_records", "decimal_comma_columns", "decode_text_bytes",
    "is_xlsx_bytes", "json_cell_text", "normalize_decimal_commas",
    "parse_csv_text", "parse_delimited_text", "parse_json_bytes",
    "parse_xlsx_bytes", "resolve_columns", "sniff_delimiter",
    "sniff_json_kind", "table_to_csv_text", "xlsx_cell_text",
    "xlsx_sheet",
]


def test_parser_names_reexported_identically():
    assert len(NAMES) == 42
    for name in NAMES:
        assert getattr(engine, name) is getattr(parsers, name), name


def test_parser_constants():
    assert engine.MAX_ROWS == 20_000
    assert engine.MAX_TEXT == 5_000_000
    assert engine.DELIMITERS[","] == "comma"
    assert "application/json" in engine.JSON_CONTENT_TYPES


def test_parser_round_trip_through_engine():
    rows = engine.parse_csv_text("order_id,amount\n1,10\n2,20\n")
    assert rows == [
        {"order_id": "1", "amount": "10"},
        {"order_id": "2", "amount": "20"},
    ]
    text = engine.table_to_csv_text(
        ["order_id", "amount"], rows)
    assert engine.parse_csv_text(text) == rows
    assert engine.content_hash(text) == parsers.content_hash(text)
    header, parsed, kind = engine.parse_json_bytes(
        b'[{"order_id": 1, "amount": 10}]')
    assert header == ["order_id", "amount"]
    assert parsed == [{"order_id": "1", "amount": "10"}]
    assert kind == "json"


def test_parser_cap_single_source_of_truth(monkeypatch):
    # Adversarial review: caps validate_rows enforces must move with
    # the parser caps, one knob in parser_caps for both halves.
    import pytest

    monkeypatch.setattr(parser_caps, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="row or"):
        engine.validate_rows(
            [{"a": "1"}, {"a": "2"}],
            {"columns": [{"name": "a"}]},
        )
    with pytest.raises(ValueError, match="data rows"):
        engine.parse_csv_text("a\n1\n2\n")
