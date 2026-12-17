"""Track L: JSON and NDJSON deliveries on every path."""

import io
import json
import re

import pytest

import checker
import engine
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
CLEAN_JSON = b'[{"order_id": 1, "amount": 10}, {"order_id": 2, "amount": 20.5}]'
DIRTY_JSON = b'[{"order_id": 1, "amount": 10}, {"order_id": 2, "amount": -5}]'
CLEAN_NDJSON = b'{"order_id": 1, "amount": 10}\n{"order_id": 2, "amount": 20}\n'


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
    client.post("/register", data={"username": "owner", "password": "password123", "accept_beta": "1", "accept_limits": "1"})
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


# --- engine JSON parsing ---


def test_parse_json_array_types_nulls_and_missing_keys():
    data = json.dumps(
        [
            {"order_id": 1, "amount": 10.5, "paid": True, "note": None},
            {"order_id": 2, "amount": 20, "extra": "x"},
        ]
    ).encode()
    header, rows, kind = engine.parse_json_bytes(data)
    assert kind == "json"
    assert header == ["order_id", "amount", "paid", "note", "extra"]
    assert rows == [
        {"order_id": "1", "amount": "10.5", "paid": "true", "note": "", "extra": ""},
        {"order_id": "2", "amount": "20", "paid": "", "note": "", "extra": "x"},
    ]
    # Stored form reparses to the same rows.
    assert engine.parse_csv_text(engine.table_to_csv_text(header, rows)) == rows


def test_parse_ndjson_blank_lines_and_single_object():
    header, rows, kind = engine.parse_json_bytes(
        b'\n{"a": 1}\n\n{"a": 2, "b": false}\n'
    )
    assert kind == "ndjson"
    assert header == ["a", "b"]
    assert rows == [{"a": "1", "b": ""}, {"a": "2", "b": "false"}]
    header, rows, kind = engine.parse_json_bytes(b'{"a": 1}')
    assert (header, rows, kind) == (["a"], [{"a": "1"}], "ndjson")


@pytest.mark.parametrize(
    "data,match",
    [
        (b'[{"a": {"b": 1}}]', "nested object"),
        (b'[{"a": [1, 2]}]', "nested array"),
        (b'[{"a": NaN}]', "not allowed"),
        (b'[{"a": Infinity}]', "not allowed"),
        (b'[{"a": 1, "a": 2}]', "Duplicate key"),
        (b"[1, 2]", "not a JSON object"),
        (b'[{"a": 1}] trailing', "after the JSON array"),
        (b'{"a": 1}\nnot json\n', "Line 2 is not valid JSON"),
        (b"[]", "no columns"),
        (b"[{}]", "no columns"),
        (b'[{"": 1}]', "no name"),
        (b"order_id,amount\n1,10\n", "not valid JSON"),
        (b'[{"a": 1},]', "not valid JSON"),
    ],
)
def test_parse_json_refusals(data, match):
    with pytest.raises(ValueError, match=match):
        engine.parse_json_bytes(data)


def test_parse_json_caps():
    many = json.dumps([{"a": i} for i in range(50)]).encode()
    with pytest.raises(ValueError, match="data rows"):
        engine.parse_json_bytes(many, max_rows=10)
    wide = json.dumps([{f"c{i}": 1 for i in range(30)}]).encode()
    with pytest.raises(ValueError, match="columns"):
        engine.parse_json_bytes(wide, max_header=10)
    grid = json.dumps([{f"c{i}": 1 for i in range(10)}] * 20).encode()
    with pytest.raises(ValueError, match="cells"):
        engine.parse_json_bytes(grid, max_cells=100)
    long_cell = json.dumps([{"a": "x" * (engine.MAX_CELL + 1)}]).encode()
    with pytest.raises(ValueError, match="characters"):
        engine.parse_json_bytes(long_cell)
    lines = b"\n".join(b'{"a": 1}' for _ in range(50))
    with pytest.raises(ValueError, match="scanned"):
        engine.parse_json_bytes(lines, max_scanned=10)
    huge_int = b'[{"a": ' + b"9" * 200 + b"}]"
    with pytest.raises(ValueError, match="too large"):
        engine.parse_json_bytes(huge_int)


def test_sniff_json_kind():
    assert engine.sniff_json_kind(CLEAN_JSON) == "json"
    assert engine.sniff_json_kind(CLEAN_NDJSON) == "ndjson"
    assert engine.sniff_json_kind(b"order_id,amount\n1,10\n") is None
    assert engine.sniff_json_kind(b"") is None
    assert engine.sniff_json_kind(b"\xff\xfe\x00") is None
    assert engine.sniff_json_kind(b'  \n [{"a": 1}]') == "json"


# --- free checker ---


def check_upload(app, filename, data):
    return app.test_client().post(
        "/check",
        data={"file": (io.BytesIO(data), filename), "template": "infer"},
        content_type="multipart/form-data",
    )


def test_checker_json_and_ndjson_uploads(app):
    resp = check_upload(app, "orders.json", DIRTY_JSON)
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "JSON array of objects" in page
    resp = check_upload(app, "orders.ndjson", CLEAN_NDJSON)
    assert resp.status_code == 200
    assert "NDJSON" in resp.get_data(as_text=True)


def test_checker_declared_json_refusal_and_caps(app):
    resp = check_upload(app, "orders.json", b"order_id,amount\n1,10\n")
    assert resp.status_code == 400
    assert "not valid JSON" in resp.get_data(as_text=True)
    many = json.dumps([{"a": i} for i in range(checker.MAX_ROWS + 1)]).encode()
    resp = check_upload(app, "orders.json", many)
    assert resp.status_code == 400
    assert "data rows" in resp.get_data(as_text=True)


# --- authenticated upload and paste ---


def test_upload_and_paste_json(client, db):
    dataset_id = make_dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (io.BytesIO(DIRTY_JSON), "orders.json")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    run = store.list_runs(db, dataset_id)[0]
    assert run["filename"] == "orders.json" and run["errors"] == 1
    # Stored source is normalized CSV text, original not kept.
    assert store.get_run_source_text(db, run["id"]) == (
        "order_id,amount\n1,10\n2,-5\n"
    )
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_text": CLEAN_NDJSON.decode()},
    )
    assert resp.status_code == 302
    run = store.list_runs(db, dataset_id)[0]
    assert run["filename"] == "pasted.json" and run["errors"] == 0


def test_upload_declared_json_refusal(client, db):
    dataset_id = make_dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (io.BytesIO(b"a,b\n1,2\n"), "orders.json")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert "not valid JSON" in resp.get_data(as_text=True)
    assert store.list_runs(db, dataset_id) == []


# --- API ingest ---


def test_ingest_json_raw_ndjson_multipart_and_diff(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    resp = ingest(
        client, dataset_id, key, CLEAN_JSON,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["passed"] is True and body["total_rows"] == 2
    assert body["diff"] is None
    resp = ingest(
        client, dataset_id, key, DIRTY_JSON,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["errors"] == 1 and body["diff"] is not None
    assert body["diff"]["violations_total_delta"] == 1
    resp = ingest(
        client, dataset_id, key, CLEAN_NDJSON,
        headers={"Content-Type": "application/x-ndjson"},
    )
    assert resp.status_code == 201
    run = store.list_runs(db, dataset_id)[0]
    assert run["filename"] == "api-upload.ndjson"
    resp = ingest(
        client, dataset_id, key,
        {"file": (io.BytesIO(CLEAN_JSON), "orders.json")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201


def test_ingest_declared_json_refusal_no_run(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    resp = ingest(
        client, dataset_id, key, b"order_id,amount\n1,10\n",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 400
    assert "not valid JSON" in resp.get_json()["error"]
    resp = ingest(
        client, dataset_id, key, b'[{"order_id": 1, "amount": {"x": 1}}]',
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 400
    assert "nested" in resp.get_json()["error"]
    assert store.list_runs(db, dataset_id) == []


# --- scheduled fetch ---


def test_fetched_file_json_decision():
    text, table, name, kind, _enc = monitor.fetched_file(CLEAN_JSON, "text/plain")
    assert text is None and table == CLEAN_JSON
    assert name == monitor.URL_JSON_FILENAME and kind == "json"
    text, table, name, kind, _enc = monitor.fetched_file(CLEAN_NDJSON, "application/json")
    assert kind == "ndjson" and name == monitor.URL_NDJSON_FILENAME
    with pytest.raises(ValueError, match="declared JSON"):
        monitor.fetched_file(b"a,b\n1,2\n", "application/json")


def test_fetch_now_and_scheduler_json(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://data.example.com/orders"}
    )
    monkeypatch.setattr(
        netguard, "fetch_https_file",
        lambda url, **kw: (DIRTY_JSON, "application/json"),
    )
    resp = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert resp.status_code == 302
    run = store.get_run(db, store.list_runs(db, dataset_id)[0]["id"])
    assert run["source"] == "url" and run["filename"] == monitor.URL_JSON_FILENAME
    assert run["errors"] == 1
    store.upsert_schedule(db, dataset_id, 60, True)
    monkeypatch.setattr(
        netguard, "fetch_https_file",
        lambda url, **kw: (CLEAN_NDJSON, "application/x-ndjson"),
    )
    made = monitor.run_due_checks(db, now="2999-01-01T00:00:00+00:00")
    assert len(made) == 1
    run = store.list_runs(db, dataset_id)[0]
    assert run["filename"] == monitor.URL_NDJSON_FILENAME and run["errors"] == 0


# --- share downloads and inference from JSON ---


def test_share_downloads_from_json_run(app, client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    resp = ingest(
        client, dataset_id, key, DIRTY_JSON,
        headers={"Content-Type": "application/json"},
    )
    run_id = resp.get_json()["run_id"]
    resp = client.post(f"/runs/{run_id}/share", data={"expires_days": "7"})
    page = resp.get_data(as_text=True)
    url = re.search(r'value="(http[^"]+/share/[^"]+)"', page).group(1)
    path = "/" + url.split("/", 3)[3]
    anon = app.test_client()
    share_page = anon.get(path)
    assert share_page.status_code == 200
    for kind in ("clean", "bad", "violations"):
        download = anon.get(f"{path}/{kind}.csv")
        assert download.status_code == 200
    clean = anon.get(f"{path}/clean.csv").get_data(as_text=True)
    assert '"1","10"' in clean and "-5" not in clean


def test_infer_contract_from_json_upload_and_paste(client, db):
    resp = client.post(
        "/datasets/new/infer",
        data={
            "inference_file": (io.BytesIO(CLEAN_JSON), "orders.json"),
            "inference_name": "Orders JSON",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "order_id" in page and "amount" in page
    resp = client.post(
        "/datasets/new/infer",
        data={"inference_text": CLEAN_NDJSON.decode()},
    )
    assert resp.status_code == 200
    assert "order_id" in resp.get_data(as_text=True)


def test_pretty_printed_json_array_and_declared_csv_wins(client, db):
    pretty = b'[\n  {"order_id": 1,\n   "amount": 10},\n  {"order_id": 2, "amount": 20}\n]'
    header, rows, kind = engine.parse_json_bytes(pretty)
    assert kind == "json" and len(rows) == 2
    # A CSV whose first line is a JSON object stays CSV when declared CSV.
    text, table, name, kind, _enc = monitor.fetched_file(
        b'{"order_id": 1}\n', "text/csv"
    )
    assert kind == "csv" and table is None
    dataset_id = make_dataset(db)
    key = make_key(client)
    resp = ingest(
        client, dataset_id, key, b'{"order_id": 1, "amount": 10}\n',
        headers={"Content-Type": "text/csv", "X-Filename": "orders.csv"},
    )
    # Parsed as CSV: the single line is a header with no data rows, so
    # ingest refuses instead of recording a JSON success.
    assert resp.status_code == 400
    assert "no data rows" in resp.get_json()["error"]
