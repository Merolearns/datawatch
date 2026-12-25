"""Track SM pins: ingest request body reading in ingest_read.

The read body (request parsing, size and format checks,
payload hashing, idempotency dispatch) moved from
ingest_account into the ingest_read leaf. ingest_account
re-exports it and recurring re-exports it onward. The
body-size cap and the filename sanitizer stay resident in
ingest_account and the leaf reads both through that module
object at call time, so patching them on ingest_account
still governs the read path.
"""

import hashlib
import pickle
import subprocess
import sys

from flask import Flask

import ingest_account
import ingest_read
import recurring


def _status(resp):
    return resp.status_code if hasattr(resp, "status_code") else resp[1]


def _ctx(data, content_type="text/csv", headers=None):
    app = Flask(__name__)
    return app.test_request_context(
        data=data, content_type=content_type, headers=headers or {})


def test_reexport_identity():
    assert ingest_account._read_ingest is ingest_read._read_ingest
    assert recurring._read_ingest is ingest_read._read_ingest


def test_shared_state_identity():
    assert ingest_account._ingest_in_flight is ingest_read._ingest_in_flight
    assert recurring._ingest_in_flight is ingest_read._ingest_in_flight
    assert ingest_account._ingest_lock is ingest_read._ingest_lock
    assert recurring._ingest_lock is ingest_read._ingest_lock


def test_module_home():
    assert ingest_read._read_ingest.__module__ == "ingest_read"


def test_import_orders_in_fresh_interpreters():
    code = (
        "import ingest_read, ingest_account, recurring\n"
        "assert ingest_account._read_ingest is ingest_read._read_ingest\n"
        "assert recurring._ingest_in_flight is ingest_read._ingest_in_flight\n"
    )
    for first in ("ingest_read", "ingest_account"):
        snippet = f"import {first}\n" + code
        result = subprocess.run(
            [sys.executable, "-c", snippet], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    data = pickle.dumps(ingest_read._read_ingest, protocol=2)
    assert pickle.loads(data) is ingest_read._read_ingest


def test_pickle_by_old_path_resolves_through_reexport():
    func = ingest_read._read_ingest
    func.__module__ = "ingest_account"
    try:
        data = pickle.dumps(func, protocol=2)
    finally:
        func.__module__ = "ingest_read"
    assert pickle.loads(data) is func


def test_cap_patch_on_ingest_account_governs(monkeypatch):
    monkeypatch.setattr(ingest_account, "MAX_INGEST_BYTES", 4)
    with _ctx(b"a,b,c,d,e\n"):
        resp = ingest_read._read_ingest({"id": 1}, 7, None)
    assert _status(resp) == 413


def test_cap_attribute_on_leaf_does_not_govern(monkeypatch):
    monkeypatch.setattr(ingest_read, "MAX_INGEST_BYTES", 4, raising=False)
    seen = {}

    def fake_admit(dataset, key_id, data, filename, scope,
                   payload_hash, is_xlsx, json_kind=None):
        seen["data"] = data
        return "admitted"

    monkeypatch.setattr(ingest_read, "_admit_ingest", fake_admit)
    with _ctx(b"a,b,c,d,e\n"):
        resp = ingest_read._read_ingest({"id": 1}, 7, None)
    assert resp == "admitted"
    assert seen["data"] == b"a,b,c,d,e\n"


def test_raw_csv_round_trip_dispatches_with_payload_hash(monkeypatch):
    seen = {}

    def fake_admit(dataset, key_id, data, filename, scope,
                   payload_hash, is_xlsx, json_kind=None):
        seen.update(data=data, filename=filename, scope=scope,
                    payload_hash=payload_hash, is_xlsx=is_xlsx,
                    json_kind=json_kind, key_id=key_id)
        return "admitted"

    monkeypatch.setattr(ingest_read, "_admit_ingest", fake_admit)
    body = b"name,age\nAda,36\n"
    with _ctx(body):
        resp = ingest_read._read_ingest({"id": 3}, 9, None)
    assert resp == "admitted"
    assert seen["data"] == body
    assert seen["filename"] == "api-upload.csv"
    assert seen["scope"] is None
    assert seen["key_id"] == 9
    assert seen["is_xlsx"] is False
    expected = hashlib.sha256(b"api-upload.csv\0" + body).hexdigest()
    assert seen["payload_hash"] == expected


def test_safe_filename_patch_on_ingest_account_governs(monkeypatch):
    seen = {}

    def fake_admit(dataset, key_id, data, filename, scope,
                   payload_hash, is_xlsx, json_kind=None):
        seen["filename"] = filename
        return "admitted"

    monkeypatch.setattr(ingest_read, "_admit_ingest", fake_admit)
    monkeypatch.setattr(
        ingest_account, "_safe_filename",
        lambda name, default="api-upload.csv": "renamed.csv")
    with _ctx(b"a,b\n1,2\n"):
        resp = ingest_read._read_ingest({"id": 1}, 7, None)
    assert resp == "admitted"
    assert seen["filename"] == "renamed.csv"


def test_declared_json_with_invalid_body_refused():
    with _ctx(b"not json at all", content_type="application/json"):
        resp = ingest_read._read_ingest({"id": 1}, 7, None)
    assert _status(resp) == 400


def test_in_flight_conflict_and_in_progress():
    scope = ("db-path", 5, 3, "key-1")
    ingest_read._ingest_in_flight[scope] = "a-different-hash"
    try:
        with _ctx(b"a,b\n1,2\n"):
            resp = ingest_read._read_ingest({"id": 3}, 9, scope)
        assert _status(resp) == 409
        body = b"a,b\n1,2\n"
        same = hashlib.sha256(b"api-upload.csv\0" + body).hexdigest()
        ingest_read._ingest_in_flight[scope] = same
        with _ctx(body):
            resp = ingest_read._read_ingest({"id": 3}, 9, scope)
        assert _status(resp) == 409
    finally:
        ingest_read._ingest_in_flight.pop(scope, None)


def test_multipart_missing_file_part_refused():
    app = Flask(__name__)
    with app.test_request_context(
            data={}, content_type="multipart/form-data"):
        resp = ingest_read._read_ingest({"id": 1}, 7, None)
    assert _status(resp) == 400
