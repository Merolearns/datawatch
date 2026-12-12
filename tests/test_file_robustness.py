"""Track U: real-world file robustness (encodings, delimiters, decimal
commas, date formats) across checker, upload, paste, ingest, and fetch."""

import io

import pytest

import checker
import engine
import monitor
import store
from app import create_app


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def upload(client, content, name="data.csv"):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return client.post(
        "/check",
        data={"template": "infer", "file": (io.BytesIO(content), name)},
        content_type="multipart/form-data",
    )


# ---- encoding matrix -------------------------------------------------------


@pytest.mark.parametrize(
    "data,label",
    [
        ("name\nRené\n".encode("utf-8"), "UTF-8"),
        (b"\xef\xbb\xbfname\nAna\n", "UTF-8"),
        ("name\nRené\n".encode("utf-16"), "UTF-16"),
        (b"\xfe\xff" + "name\nRené\n".encode("utf-16-be"), "UTF-16"),
        ("name\n“René”\n".encode("cp1252"), "Windows-1252 (assumed)"),
    ],
)
def test_decode_matrix(data, label):
    text, encoding = engine.decode_text_bytes(data)
    assert encoding == label
    assert "René" in text or "Ana" in text
    assert "\ufeff" not in text


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        b"name,amount\nAna,\x81\n",  # undefined in Windows-1252 too
        b"\xff\xfe\x61",  # truncated UTF-16
        b"a,b\n1,\x02\n",  # control character in text
    ],
)
def test_decode_refuses_binary(data):
    with pytest.raises(ValueError):
        engine.decode_text_bytes(data)


def test_checker_utf16_upload(client):
    content = "name;city\nRené;Zürich\nAna;Lisboa\n".encode("utf-16")
    resp = upload(client, content)
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "Encoding UTF-16" in body and "semicolon" in body


def test_checker_binary_upload_refused(client):
    resp = upload(client, b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRxxxx")
    assert resp.status_code == 400
    assert "does not look like text" in resp.get_data(as_text=True)


# ---- delimiter matrix ------------------------------------------------------


@pytest.mark.parametrize(
    "text,delimiter",
    [
        ("a,b\n1,2\n3,4\n", ","),
        ("a;b\n1;2\n3;4\n", ";"),
        ("a\tb\n1\t2\n3\t4\n", "\t"),
        ("a|b\n1|2\n3|4\n", "|"),
        ("only\n1\n2\n", ","),
        # Comma file whose values contain semicolons and tabs.
        ('note,amount\n"a;b;c",1\n"d\te",2\n', ","),
        # Semicolon file whose decimal values contain commas.
        ("name;amount\nAna;1.234,56\nBob;7,50\n", ";"),
        # Tab paste whose values contain commas.
        ("name\tnote\nAna\thello, world\nBob\thi, there\n", "\t"),
    ],
)
def test_sniff_delimiter_matrix(text, delimiter):
    assert engine.sniff_delimiter(text) == delimiter


def test_parse_delimited_normalizes_storage():
    header, rows, stored, info = engine.parse_delimited_text(
        "name|amount\nAna|5\nBob|7\n"
    )
    assert header == ["name", "amount"]
    assert rows[0] == {"name": "Ana", "amount": "5"}
    assert stored == "name,amount\nAna,5\nBob,7\n"
    assert info == "pipe-delimited"


def test_parse_delimited_comma_keeps_original_text():
    text = "a,b\n1,2\n"
    _header, _rows, stored, info = engine.parse_delimited_text(text)
    assert stored is text
    assert info == "comma-delimited"


def test_parse_delimited_caps_unchanged():
    text = "a;b\n" + "1;2\n" * (engine.MAX_ROWS + 1)
    with pytest.raises(ValueError, match="data rows"):
        engine.parse_delimited_text(text)


# ---- decimal comma matrix --------------------------------------------------


@pytest.mark.parametrize(
    "cell,expected",
    [
        ("1234,56", "1234.56"),
        ("1.234,56", "1234.56"),
        ("1.234.567,89", "1234567.89"),
        ("-7,50", "-7.50"),
        ("0,5", "0.5"),
        ("42", "42"),
        ("1.5", "1.5"),
        ("1,234", "1.234"),  # decimal comma, not thousands
        ("12.34,56", "12.34,56"),  # broken grouping: left alone
        ("hello, world", "hello, world"),
    ],
)
def test_decimal_comma_matrix(cell, expected):
    records = [[cell]]
    engine.normalize_decimal_commas(records)
    assert records[0][0] == expected


def test_semicolon_decimal_comma_end_to_end(client):
    content = "name;amount\nAna;1.234,56\nBob;-7,50\n"
    resp = upload(client, content)
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "semicolon-delimited" in body
    assert "decimal commas normalized" in body
    assert "1234.56" in body


def test_comma_file_decimal_comma_not_guessed():
    # In a comma file the value arrives quoted; it must stay text and
    # fail a number check rather than being silently reinterpreted.
    contract = {"name": "t", "columns": [
        {"name": "amount", "type": "number", "required": True}]}
    _header, rows, _stored, info = engine.parse_delimited_text(
        'amount\n"1,5"\n'
    )
    assert rows[0]["amount"] == "1,5"
    assert "decimal" not in info
    result = engine.validate(rows, contract)
    assert result["summary"]["errors"] == 1


# ---- date matrix -----------------------------------------------------------


@pytest.mark.parametrize(
    "value,declared,expected",
    [
        ("2026-03-04", None, "2026-03-04"),
        ("2026-3-4", None, "2026-03-04"),
        ("03/04/2026", "mdy", "2026-03-04"),
        ("03/04/2026", "dmy", "2026-04-03"),
        ("03/04/2026", "iso", None),
        ("13/04/2026", None, "2026-04-13"),  # provably day first
        ("04/13/2026", None, "2026-04-13"),  # provably month first
        ("2026-02-30", None, None),
        ("31/04/2026", None, None),
        ("04/31/2026", "mdy", None),
        ("2026/03/04", None, None),
        ("March 4, 2026", None, None),
    ],
)
def test_parse_date_matrix(value, declared, expected):
    parsed, ambiguous = engine.parse_date(value, declared)
    assert (parsed.isoformat() if parsed else None) == expected
    assert ambiguous is False


def test_ambiguous_slash_date_flagged_not_guessed():
    parsed, ambiguous = engine.parse_date("03/04/2026")
    assert parsed is None and ambiguous is True
    contract = {"name": "t", "columns": [
        {"name": "when", "type": "date", "required": True}]}
    result = engine.validate([{"when": "03/04/2026"}], contract)
    assert result["summary"]["errors"] == 1
    assert "ambiguous" in result["violations"][0]["message"]


def test_declared_date_format_validates_and_ranges():
    contract = {"name": "t", "columns": [{
        "name": "when", "type": "date", "required": True,
        "date_format": "dmy", "min": "01/01/2026", "max": "2026-12-31",
    }]}
    ok = engine.validate([{"when": "03/04/2026"}], contract)
    assert ok["summary"]["errors"] == 0
    early = engine.validate([{"when": "31/12/2025"}], contract)
    assert early["summary"]["errors"] == 1
    assert early["violations"][0]["rule"] == "range"


def test_date_format_contract_validation():
    base = {"name": "t", "columns": [{"name": "when", "type": "date"}]}
    engine.validate_contract(
        {"name": "t", "columns": [{**base["columns"][0],
                                   "date_format": "mdy"}]})
    with pytest.raises(ValueError, match="date format"):
        engine.validate_contract(
            {"name": "t", "columns": [{**base["columns"][0],
                                       "date_format": "ymd"}]})
    with pytest.raises(ValueError, match="needs a date column"):
        engine.validate_contract(
            {"name": "t", "columns": [{"name": "n", "type": "number",
                                       "date_format": "mdy"}]})


def test_xlsx_serial_date_and_time_cells():
    import datetime

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["when", "at", "amount"])
    # A raw Excel serial with a date format, as client exports carry.
    ws.append([46116, datetime.time(13, 45), 5])  # 2026-04-04
    ws["A2"].number_format = "YYYY-MM-DD"
    ws["B2"].number_format = "HH:MM:SS"
    buf = io.BytesIO()
    wb.save(buf)
    header, rows = engine.parse_xlsx_bytes(buf.getvalue())
    assert header == ["when", "at", "amount"]
    assert rows[0]["when"] == "2026-04-04"
    assert rows[0]["at"] == "13:45:00"
    contract = {"name": "t", "columns": [
        {"name": "when", "type": "date", "required": True}]}
    assert engine.validate(rows, contract)["summary"]["errors"] == 0


# ---- authenticated paths ---------------------------------------------------


def make_dataset(tmp_path):
    db = str(tmp_path / "test.db")
    store.init_db(db)
    uid = store.create_user(db, "owner", "hash")
    contract = {"name": "orders", "columns": [
        {"name": "name", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ]}
    dataset_id = store.create_dataset(db, uid, "orders", contract)
    return db, store.get_dataset(db, dataset_id)


def test_execute_run_semicolon_decimal_stored_normalized(tmp_path):
    db, dataset = make_dataset(tmp_path)
    run_id, result = monitor.execute_run(
        db, dataset, "name;amount\nAna;1.234,56\nBob;7,50\n",
        "orders.csv", source="manual",
    )
    assert result["summary"]["errors"] == 0
    assert result["source_info"] == (
        "semicolon-delimited, decimal commas normalized to decimal points"
    )
    run = store.get_run(db, run_id)
    assert run["source_info"] == result["source_info"]
    stored = store.get_last_csv(db, dataset["id"])
    assert "Ana,1234.56" in stored["text"]


def test_execute_run_duplicate_across_delimiters(tmp_path):
    db, dataset = make_dataset(tmp_path)
    first_id, _ = monitor.execute_run(
        db, dataset, "name;amount\nAna;5\n", "a.csv", source="api")
    _second_id, result = monitor.execute_run(
        db, dataset, "name,amount\nAna,5\n", "b.csv", source="api")
    assert result["duplicate_of_run_id"] == first_id


def test_fetched_declared_csv_semicolon_utf16():
    body = "name;amount\nAna;5\n".encode("utf-16")
    text, table_bytes, _filename, kind, encoding = monitor.fetched_file(body, "text/csv")
    assert encoding == "UTF-16"
    assert kind == "csv" and table_bytes is None
    assert engine.sniff_delimiter(text) == ";"


def test_fetched_binary_refused():
    with pytest.raises(ValueError, match="does not look like text"):
        monitor.fetched_file(b"\x89PNG\r\n\x1a\n\x00\x00", "text/csv")


def test_checker_read_csv_cp1252_still_disclosed():
    header, rows, info = checker.read_csv(
        "name;city\nRené;Zürich\n".encode("cp1252"))
    assert header == ["name", "city"]
    assert rows[0][0] == "René"
    assert info == "Encoding Windows-1252 (assumed), semicolon-delimited"


def test_string_column_decimal_comma_preserved(tmp_path):
    db = str(tmp_path / "test.db")
    store.init_db(db)
    uid = store.create_user(db, "owner2", "hash")
    contract = {"name": "codes", "columns": [
        {"name": "code", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ]}
    dataset_id = store.create_dataset(db, uid, "codes", contract)
    dataset = store.get_dataset(db, dataset_id)
    _run_id, result = monitor.execute_run(
        db, dataset, "code;amount\n1,50;2,50\n", "codes.csv",
        source="manual", source_encoding="UTF-8",
    )
    assert result["summary"]["errors"] == 0
    assert result["source_info"].startswith("Encoding UTF-8, semicolon")
    stored = store.get_last_csv(db, dataset_id)
    assert '"1,50",2.50' in stored["text"]


def test_control_after_header_refused():
    text = "a,b\n" + "1,2\n" * 3000 + "3,\x00\n"
    with pytest.raises(ValueError, match="does not look like text"):
        engine.decode_text_bytes(text.encode("utf-8"))


def test_declared_format_beats_over_12_inference():
    assert engine.parse_date("13/02/2026", "mdy") == (None, False)
    assert engine.parse_date("02/13/2026", "dmy") == (None, False)


def test_sniff_records_with_embedded_newlines():
    text = 'name;note\nAna;"line one\nline two; still note"\nBob;"x\ny"\n'
    assert engine.sniff_delimiter(text) == ";"


def test_header_direction_controls_refused():
    with pytest.raises(ValueError, match="direction-control"):
        engine.parse_delimited_text("name\u202e,amount\nAna,5\n")
