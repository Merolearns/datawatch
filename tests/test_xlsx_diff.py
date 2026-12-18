"""Track E: XLSX on every delivery path plus run diffs."""

import io
import re
import zipfile

import openpyxl
import pytest

import engine
import parser_caps
import xlsx_parsers
import monitor
import netguard
import ingest_account
import recurring
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
XLSX_CTYPE = engine.XLSX_CONTENT_TYPE


def xlsx_bytes(rows, sheet_title="Sheet"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_title
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


CLEAN_XLSX = xlsx_bytes([["order_id", "amount"], [1, 10], [2, 20]])
DIRTY_XLSX = xlsx_bytes(
    [["order_id", "amount"], [1, 10], [2, -5], [2, 7], [None, 3]]
)
CLEAN_CSV = "order_id,amount\n1,10\n2,20\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(ingest_account, "ingest_limiter", recurring.KeyRateLimiter())
    monkeypatch.setattr(
        ingest_account, "account_ingest_limiter", recurring.KeyRateLimiter(limit=120)
    )


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register", data={"username": "owner", "password": "password123"})
    return client


def make_dataset(db):
    user = store.get_user(db, "owner")
    return store.create_dataset(db, user["id"], "orders", CONTRACT)


def make_key(client):
    page = client.post("/account/api-keys", data={"name": "ci"}).get_data(as_text=True)
    return re.search(r'value="(dw_live_[^"]+)"', page).group(1)


def ingest(client, dataset_id, key, data, **kwargs):
    headers = {"Authorization": f"Bearer {key}", **kwargs.pop("headers", {})}
    return client.post(
        f"/api/datasets/{dataset_id}/ingest", data=data, headers=headers, **kwargs
    )


# --- engine XLSX parsing ---


def test_parse_xlsx_types_dates_and_blanks():
    import datetime

    data = xlsx_bytes(
        [
            [None, None],
            ["order_id", "amount", "when", "flag", None],
            [1, 10.5, datetime.date(2026, 1, 2), True, None],
            [None, None, None, None, None],
            [2, 20, datetime.datetime(2026, 1, 3, 9, 30), False, None],
        ]
    )
    header, rows = engine.parse_xlsx_bytes(data)
    assert header == ["order_id", "amount", "when", "flag"]
    assert rows == [
        {"order_id": "1", "amount": "10.5", "when": "2026-01-02", "flag": "true"},
        {"order_id": "2", "amount": "20", "when": "2026-01-03", "flag": "false"},
    ]
    # Stored form reparses to the same rows.
    assert engine.parse_csv_text(engine.table_to_csv_text(header, rows)) == rows


def test_parse_xlsx_first_sheet_only_and_formula_cached_value():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["order_id", "amount"])
    ws.append([1, "=1+1"])  # no cached value in a fresh workbook
    other = wb.create_sheet("Other")
    other.append(["nope"])
    other.append(["x"])
    buf = io.BytesIO()
    wb.save(buf)
    header, rows = engine.parse_xlsx_bytes(buf.getvalue())
    assert header == ["order_id", "amount"]
    assert rows == [{"order_id": "1", "amount": ""}]


def test_parse_xlsx_rejects_corrupt_and_non_workbook():
    with pytest.raises(ValueError, match="not a valid XLSX"):
        engine.parse_xlsx_bytes(b"PK\x03\x04" + b"garbage" * 10)
    with pytest.raises(ValueError, match="not a valid XLSX"):
        engine.parse_xlsx_bytes(b"order_id,amount\n1,10\n")
    # A plain zip is not a workbook.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "hi")
    with pytest.raises(ValueError, match="not a valid XLSX"):
        engine.parse_xlsx_bytes(buf.getvalue())


def test_parse_xlsx_caps(monkeypatch):
    # Row cap (authenticated limit, above the free checker's 2000).
    rows = [["order_id", "amount"]] + [[i, 1] for i in range(engine.MAX_ROWS + 1)]
    with pytest.raises(ValueError, match="data rows"):
        engine.parse_xlsx_bytes(xlsx_bytes(rows))
    # Header width cap.
    wide = [[f"c{i}" for i in range(engine.MAX_HEADER + 1)], [1] * 201]
    with pytest.raises(ValueError, match="header columns"):
        engine.parse_xlsx_bytes(xlsx_bytes(wide))
    # Cell length cap (openpyxl truncates at Excel's 32767 on write, so
    # shrink the cap to prove the check fires on crafted files).
    long_cell = [["order_id", "amount"], [1, "x" * 100]]
    monkeypatch.setattr(parser_caps, "MAX_CELL", 50)
    with pytest.raises(ValueError, match="characters"):
        engine.parse_xlsx_bytes(xlsx_bytes(long_cell))
    monkeypatch.undo()
    # Extra values beyond the header are an error, never dropped.
    extra = [["order_id", "amount"], [1, 10, "stray"]]
    with pytest.raises(ValueError, match="Add header names"):
        engine.parse_xlsx_bytes(xlsx_bytes(extra))
    # Duplicate and blank header names.
    with pytest.raises(ValueError, match="duplicate"):
        engine.parse_xlsx_bytes(xlsx_bytes([["a", "a"], [1, 2]]))
    with pytest.raises(ValueError, match="no header name"):
        engine.parse_xlsx_bytes(xlsx_bytes([["a", None, "b"], [1, 2, 3]]))
    # Empty sheet.
    with pytest.raises(ValueError, match="empty"):
        engine.parse_xlsx_bytes(xlsx_bytes([]))


def test_parse_xlsx_deadline(monkeypatch):
    monkeypatch.setattr(xlsx_parsers, "XLSX_PARSE_DEADLINE", -1)
    rows = [["order_id", "amount"]] + [[i, 1] for i in range(600)]
    with pytest.raises(ValueError, match="took too long"):
        engine.parse_xlsx_bytes(xlsx_bytes(rows))


def test_parse_xlsx_decompression_budget():
    # Many entries trip the shared zip budget before openpyxl runs.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(engine.XLSX_MAX_ENTRIES + 1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", "<x/>")
    with pytest.raises(ValueError, match="expands too large"):
        engine.parse_xlsx_bytes(buf.getvalue())


# --- authenticated upload ---


def test_upload_xlsx_run_and_recheck(client, db):
    dataset_id = make_dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (io.BytesIO(DIRTY_XLSX), "orders.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    run_id = int(resp.headers["Location"].rsplit("/", 1)[1])
    run = store.get_run(db, run_id)
    assert run["filename"] == "orders.xlsx"
    assert run["total_rows"] == 4 and run["errors"] == 3
    # Stored source is CSV text of the sheet; re-check runs it again.
    assert store.get_run_source_text(db, run_id).startswith("order_id,amount\n")
    resp = client.post(f"/datasets/{dataset_id}/run-now")
    assert resp.status_code == 302
    rerun = store.get_run(db, int(resp.headers["Location"].rsplit("/", 1)[1]))
    assert rerun["errors"] == 3 and rerun["source"] == "scheduled"


def test_upload_xlsx_sniffed_by_magic_and_refused_when_fake(client, db):
    dataset_id = make_dataset(db)
    # Workbook bytes under a .csv name are still read as XLSX.
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (io.BytesIO(CLEAN_XLSX), "orders.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    # A .xlsx name without workbook magic is refused, no run created.
    before = len(store.list_runs(db, dataset_id))
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (io.BytesIO(b"order_id,amount\n1,10\n"), "orders.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert "not a valid XLSX workbook" in resp.get_data(as_text=True)
    assert len(store.list_runs(db, dataset_id)) == before
    # Corrupt workbook: clear error, no run.
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (io.BytesIO(b"PK\x03\x04junk"), "orders.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert "not a valid XLSX workbook" in resp.get_data(as_text=True)
    assert len(store.list_runs(db, dataset_id)) == before


def test_upload_xlsx_header_only_refused(client, db):
    dataset_id = make_dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={
            "csv_file": (
                io.BytesIO(xlsx_bytes([["order_id", "amount"]])),
                "orders.xlsx",
            )
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert "no data rows" in resp.get_data(as_text=True)
    assert store.list_runs(db, dataset_id) == []


# --- API ingest ---


def test_ingest_xlsx_raw_multipart_and_diff(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    # Raw body with the XLSX content type.
    resp = ingest(
        client, dataset_id, key, DIRTY_XLSX, content_type=XLSX_CTYPE
    )
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["total_rows"] == 4 and body["errors"] == 3
    assert body["diff"] is None  # first run
    run = store.get_run(db, body["run_id"])
    assert run["filename"] == "api-upload.xlsx"
    # Multipart part, clean file: diff shows the improvement.
    resp = ingest(
        client,
        dataset_id,
        key,
        {"file": (io.BytesIO(CLEAN_XLSX), "orders.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    diff = resp.get_json()["diff"]
    assert diff["previous_run_id"] == body["run_id"]
    assert diff["total_rows_delta"] == -2
    assert diff["violations_total_delta"] == -3
    assert diff["score_delta"] > 0
    resolved = {(item["column"], item["rule"]) for item in diff["resolved_violation_types"]}
    assert resolved == {
        ("amount", "range"),
        ("order_id", "unique"),
        ("order_id", "required"),
    }
    assert diff["new_violation_types"] == []
    changes = {c["column"]: c for c in diff["column_changes"]}
    assert changes["order_id"] == {
        "column": "order_id", "before": 2, "after": 0, "delta": -2,
    }
    assert changes["amount"]["delta"] == -1


def test_ingest_xlsx_declared_but_invalid_refused(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    resp = ingest(
        client, dataset_id, key, b"order_id,amount\n1,10\n",
        content_type=XLSX_CTYPE,
    )
    assert resp.status_code == 400
    assert "not a valid XLSX workbook" in resp.get_json()["error"]
    resp = ingest(
        client,
        dataset_id,
        key,
        {"file": (io.BytesIO(b"PK\x03\x04junk"), "orders.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert "Could not validate the XLSX file" in resp.get_json()["error"]
    assert store.list_runs(db, dataset_id) == []


def test_ingest_csv_still_works_and_diff_null_then_present(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    first = ingest(client, dataset_id, key, CLEAN_CSV)
    assert first.status_code == 201 and first.get_json()["diff"] is None
    second = ingest(client, dataset_id, key, "order_id,amount\n1,-1\n")
    diff = second.get_json()["diff"]
    assert diff["violations_total_delta"] == 1
    assert diff["new_violation_types"] == [
        {"column": "amount", "rule": "range", "severity": "error", "count": 1}
    ]


# --- URL fetch ---


def test_fetch_now_xlsx_by_magic_and_content_type(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://data.example.com/export"}
    )
    # Workbook bytes served as octet-stream: magic bytes decide.
    monkeypatch.setattr(
        netguard, "fetch_https_file",
        lambda url, **kw: (CLEAN_XLSX, "application/octet-stream"),
    )
    resp = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert resp.status_code == 302
    run = store.get_run(db, int(resp.headers["Location"].rsplit("/", 1)[1]))
    assert run["source"] == "url" and run["filename"] == monitor.URL_XLSX_FILENAME
    assert run["errors"] == 0
    # Declared XLSX but not a workbook: clear error, no run.
    monkeypatch.setattr(
        netguard, "fetch_https_file",
        lambda url, **kw: (b"order_id,amount\n1,10\n", XLSX_CTYPE),
    )
    before = len(store.list_runs(db, dataset_id))
    resp = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert resp.status_code == 400
    assert "declared XLSX" in resp.get_data(as_text=True)
    assert len(store.list_runs(db, dataset_id)) == before


def test_scheduler_fetches_xlsx_source(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_schedule(db, dataset_id, 60, True)
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://d.example.com/x"}
    )
    monkeypatch.setattr(
        netguard, "fetch_https_file", lambda url, **kw: (DIRTY_XLSX, XLSX_CTYPE)
    )
    made = monitor.run_due_checks(db, now="2999-01-01T00:00:00+00:00")
    assert len(made) == 1
    run = store.get_run(db, made[0]["run_id"])
    assert run["source"] == "url" and run["filename"] == monitor.URL_XLSX_FILENAME
    assert run["errors"] == 3


def test_fetched_file_decision():
    text, xlsx, name, kind, _enc = monitor.fetched_file(CLEAN_XLSX, "text/csv")
    assert text is None and xlsx == CLEAN_XLSX and name == monitor.URL_XLSX_FILENAME
    assert kind == "xlsx"
    text, xlsx, name, kind, _enc = monitor.fetched_file(CLEAN_CSV.encode(), "text/csv")
    assert text == CLEAN_CSV and xlsx is None and name == monitor.URL_FILENAME
    assert kind == "csv"
    with pytest.raises(ValueError, match="declared XLSX"):
        monitor.fetched_file(b"nope", XLSX_CTYPE)
    with pytest.raises(ValueError, match="does not look like text"):
        monitor.fetched_file(b"\xff\xfe\x00", "text/csv")


# --- run diff surfaces ---


def _seed_two_runs(client, db, dataset_id):
    key = make_key(client)
    first = ingest(client, dataset_id, key, DIRTY_XLSX, content_type=XLSX_CTYPE)
    second = ingest(client, dataset_id, key, CLEAN_CSV)
    return first.get_json()["run_id"], second.get_json()["run_id"]


def test_run_page_and_share_page_show_diff(client, db):
    dataset_id = make_dataset(db)
    first_id, second_id = _seed_two_runs(client, db, dataset_id)
    page = client.get(f"/runs/{second_id}").get_data(as_text=True)
    assert "What changed since the previous run" in page
    assert f"run #{first_id}" in page
    assert "Fixed since last time" in page
    # First run has no diff section.
    page = client.get(f"/runs/{first_id}").get_data(as_text=True)
    assert "What changed since the previous run" not in page
    # Share page carries the same summary for the client.
    resp = client.post(f"/runs/{second_id}/share", data={"expires_days": "7"})
    share_url = re.search(r"/share/([A-Za-z0-9_-]+)", resp.get_data(as_text=True))
    assert share_url
    anon = client.application.test_client()
    page = anon.get(f"/share/{share_url.group(1)}").get_data(as_text=True)
    assert "What changed since the previous run" in page
    assert "Fixed since last time" in page
    # Clean/problem downloads work for the XLSX-sourced first run too.
    resp = client.post(f"/runs/{first_id}/share", data={"expires_days": "7"})
    token = re.search(r"/share/([A-Za-z0-9_-]+)", resp.get_data(as_text=True)).group(1)
    clean = anon.get(f"/share/{token}/clean.csv").get_data(as_text=True)
    assert '"1","10"' in clean and "-5" not in clean
    bad = anon.get(f"/share/{token}/bad.csv").get_data(as_text=True)
    assert "'-5" in bad  # formula-escaped on download


def test_runs_api_diff_chain(client, db):
    dataset_id = make_dataset(db)
    first_id, second_id = _seed_two_runs(client, db, dataset_id)
    runs = client.get(f"/api/datasets/{dataset_id}/runs").get_json()
    assert [run["id"] for run in runs] == [second_id, first_id]
    assert runs[0]["diff"]["previous_run_id"] == first_id
    assert runs[0]["diff"]["violations_total_delta"] == -3
    assert runs[1]["diff"] is None
    assert runs[0]["contract_version_no"] == 1


def test_run_diff_math_and_top_movers():
    current = {
        "score": 90.0,
        "total_rows": 10,
        "violations_total": 7,
        "violations_summary": [
            {"column": "a", "rule": "type", "count": 5},
            {"column": "b", "rule": "required", "count": 2},
        ],
    }
    previous = {
        "id": 3,
        "created_at": "2026-12-01T00:00:00+00:00",
        "score": 95.5,
        "total_rows": 12,
        "violations_total": 4,
        "violations_summary": [
            {"column": "a", "rule": "type", "count": 1},
            {"column": "c", "rule": "unique", "count": 3},
        ],
    }
    diff = engine.run_diff(current, previous)
    assert diff["score_delta"] == -5.5
    assert diff["total_rows_delta"] == -2
    assert diff["violations_total_delta"] == 3
    assert diff["new_violation_types"] == [
        {"column": "b", "rule": "required", "severity": "error", "count": 2}
    ]
    assert diff["resolved_violation_types"] == [
        {"column": "c", "rule": "unique", "severity": "error", "count": 3}
    ]
    assert diff["column_changes"] == [
        {"column": "a", "before": 1, "after": 5, "delta": 4},
        {"column": "c", "before": 3, "after": 0, "delta": -3},
        {"column": "b", "before": 0, "after": 2, "delta": 2},
    ]
    assert engine.run_diff(current, None) is None
