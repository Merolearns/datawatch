"""Track LF: ingest admission, validation, and response builders
extracted into ingest_admission.

ingest_account re-exports every moved name identically, and
recurring re-exports them from ingest_account, so endpoint
names, URLs, and methods are unchanged. The leaf never imports
ingest_account or recurring and is canonical for patching the
moved names.
"""

import re
import subprocess
import sys

import pytest

import ingest_account
import ingest_admission
import recurring
import store
from app import create_app

MOVED = (
    "API_VIOLATION_LIMIT",
    "_admit_ingest",
    "_ingest_response",
    "_ingest_slots",
    "_json_error",
    "_validate_ingest",
)

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
CLEAN = "order_id,amount\n1,10\n2,20\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(
        ingest_account, "ingest_limiter", recurring.KeyRateLimiter())
    monkeypatch.setattr(
        ingest_account, "account_ingest_limiter",
        recurring.KeyRateLimiter(limit=120))


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "lf.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


def _dataset_and_key(app, db):
    client = app.test_client()
    client.post(
        "/register", data={"username": "owner", "password": "password123"})
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(db, user["id"], "orders", CONTRACT)
    page = client.post(
        "/account/api-keys", data={"name": "ci"}).get_data(as_text=True)
    key = re.search(r'value="(dw_live_[^"]+)"', page).group(1)
    return dataset_id, key


def test_moved_names_reexport_identically():
    for name in MOVED:
        assert getattr(ingest_account, name) is getattr(
            ingest_admission, name), name
        assert getattr(recurring, name) is getattr(
            ingest_admission, name), name
    assert ingest_admission.API_VIOLATION_LIMIT == 100


def test_leaf_imports_without_ingest_account_or_recurring():
    code = (
        "import sys, ingest_admission; "
        "assert 'ingest_account' not in sys.modules; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_ingest_round_trip_through_moved_chain(app, db):
    dataset_id, key = _dataset_and_key(app, db)
    url = f"/api/datasets/{dataset_id}/ingest"
    headers = {"X-API-Key": key, "Idempotency-Key": "lf-key-1"}
    resp = app.test_client().post(
        url, data=CLEAN, headers=headers, content_type="text/csv")
    assert resp.status_code == 201
    body = resp.json
    assert body["dataset_id"] == dataset_id and body["passed"] is True
    assert body["total_rows"] == 2 and body["violations"] == []
    assert body["report_url"].endswith(f"/runs/{body['run_id']}")
    replay = app.test_client().post(
        url, data=CLEAN, headers=headers, content_type="text/csv")
    assert replay.status_code == 201
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json["run_id"] == body["run_id"]


def test_leaf_admission_and_validation_round_trip(app, db):
    dataset_id, key = _dataset_and_key(app, db)
    dataset = store.get_dataset(db, dataset_id)
    key_id = store.list_api_keys(db, dataset["user_id"])[0]["id"]
    with app.app_context():
        err = ingest_admission._json_error("Nope.", 418, **{"X-Test": "1"})
        assert err.status_code == 418
        assert err.headers["X-Test"] == "1"
        assert err.get_json() == {"error": "Nope."}
        # Both admission slots held: the next admission is refused.
        assert ingest_admission._ingest_slots.acquire(blocking=False)
        assert ingest_admission._ingest_slots.acquire(blocking=False)
        try:
            busy = ingest_admission._admit_ingest(
                dataset, key_id, CLEAN.encode(), "orders.csv",
                None, "hash", False)
            assert busy.status_code == 429
            assert busy.get_json() == {
                "error": "Ingest is busy. Try again shortly."}
        finally:
            ingest_admission._ingest_slots.release()
            ingest_admission._ingest_slots.release()
        # A payload with no usable data rows is refused as a 400
        # by the validator.
        bad = ingest_admission._validate_ingest(
            dataset, key_id, b"\xff\xfe\x00bad", "orders.csv",
            None, "hash", False)
        assert bad.status_code == 400
        assert bad.get_json() == {
            "error": "Could not validate the CSV: "
                     "The CSV has no data rows."}
