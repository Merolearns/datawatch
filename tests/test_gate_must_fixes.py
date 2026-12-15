"""Track R: launch-gate must-fixes.

F1 JSON key-count pre-scan, F2 source header host binding, F3 PBKDF2
600k with rehash-on-login and dummy-hash timing equalization, plus
contract import deep-nesting returning 400 instead of 500.
"""

import hashlib
import json
import time
import tracemalloc

import pytest

import auth
import engine
import netguard
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
HEADER_VALUE = "Bearer s3cr3t-source-key"
CHECKER_CAPS = dict(
    max_rows=2000,
    max_scanned=10_000,
    max_header=100,
    max_cells=None,
    max_text=5_000_000,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)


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
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123", "accept_beta": "1", "accept_limits": "1"})
    return c


@pytest.fixture
def public_dns(monkeypatch):
    def resolve(host, port, type=None):
        return [(2, 1, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(netguard.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(netguard.resolve_public_ips, "__defaults__", (resolve,))


def make_dataset(db):
    user = store.get_user(db, "owner")
    return store.create_dataset(db, user["id"], "orders", CONTRACT)


def save_settings(client, dataset_id, **data):
    return client.post(f"/datasets/{dataset_id}/recurring-settings", data=data)


# --- F1: JSON key-count pre-scan ---


def huge_object_bytes(keys=400_000):
    return json.dumps(
        {f"k{i}": 0 for i in range(keys)}, separators=(",", ":")
    ).encode()


def assert_refused_bounded(fn, match):
    # Before the pre-scan these shapes took 1.4s to 7s and ~120 MB.
    # Peak traced memory is the deterministic bound; the time cap is
    # generous because suite machines run under heavy parallel load.
    tracemalloc.start()
    start = time.monotonic()
    try:
        with pytest.raises(ValueError, match=match):
            fn()
    finally:
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert peak < 32 * 1024 * 1024
    assert time.monotonic() - start < 5.0


@pytest.mark.parametrize(
    "data",
    [
        huge_object_bytes(),
        b"[" + huge_object_bytes() + b"]",
        b'[{"a":' + huge_object_bytes() + b"}]",
        ("{" + ",".join(f'"k{i}" : 0' for i in range(400_000)) + "}").encode(),
        json.dumps(
            {f"}}k{i}": 0 for i in range(400_000)}, separators=(",", ":")
        ).encode(),
        json.dumps(
            [{f"k{i}": {"x": 1} for i in range(200_000)}],
            separators=(",", ":"),
        ).encode(),
    ],
    ids=[
        "ndjson",
        "array",
        "nested-object",
        "spaced-colons",
        "brace-keys",
        "outer-with-nested-values",
    ],
)
def test_huge_object_refused_fast(data):
    assert_refused_bounded(
        lambda: engine.parse_json_bytes(data), "up to 1,000 keys"
    )


def test_malformed_tail_does_not_bypass_precheck():
    # Checker concern: breaking syntax at the end must not skip the
    # key bound and hand the giant object to the decoder.
    giant = huge_object_bytes()
    for data in (giant[:-1], b"[" + giant, b'{"a":1}\n' + giant + b'\n{"b":'):
        assert_refused_bounded(
            lambda data=data: engine.parse_json_bytes(data),
            "up to 1,000 keys",
        )


def test_deep_nesting_refused_fast():
    assert_refused_bounded(
        lambda: engine.parse_json_bytes(b"[" * 500_000 + b"]" * 500_000),
        "nested too deeply",
    )


def test_huge_object_refused_fast_checker_caps():
    data = huge_object_bytes()
    assert_refused_bounded(
        lambda: engine.parse_json_bytes(data, **CHECKER_CAPS),
        "up to 1,000 keys",
    )


def test_sniff_huge_first_line_does_not_materialize():
    data = huge_object_bytes()
    tracemalloc.start()
    try:
        assert engine.sniff_json_kind(data) == "ndjson"
    finally:
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert peak < 32 * 1024 * 1024


def test_total_keys_bound_refuses():
    # 600 rows x 1000 keys: each object is at the per-object cap, the
    # file total is over the cell budget.
    row = {f"k{i}": 0 for i in range(1000)}
    data = json.dumps([row] * 600, separators=(",", ":")).encode()
    with pytest.raises(ValueError, match="keys"):
        engine.parse_json_bytes(data)


def test_legit_grids_still_parse():
    grid = [{f"c{j}": j for j in range(25)} for _ in range(2000)]
    header, rows, kind = engine.parse_json_bytes(
        json.dumps(grid, separators=(",", ":")).encode()
    )
    assert kind == "json" and len(header) == 25 and len(rows) == 2000
    wide = [{f"c{j}": "value text here" for j in range(100)} for _ in range(200)]
    header, rows, _ = engine.parse_json_bytes(
        json.dumps(wide, separators=(",", ":")).encode(), **CHECKER_CAPS
    )
    assert len(header) == 100 and len(rows) == 200


def test_cell_json_text_not_refused_for_keys():
    # Key-like patterns inside a string cell trigger the exact scan,
    # which clears the file; refusal is the cell-length cap instead.
    cell = json.dumps({f"k{i}": 0 for i in range(50_000)})
    data = json.dumps([{"a": cell}], separators=(",", ":")).encode()
    with pytest.raises(ValueError, match="characters"):
        engine.parse_json_bytes(data)


def test_wide_row_at_key_cap_reaches_header_cap():
    data = json.dumps(
        [{f"k{i}": i for i in range(1000)}], separators=(",", ":")
    ).encode()
    with pytest.raises(ValueError, match="200 columns"):
        engine.parse_json_bytes(data)


# --- F2: source header host binding ---


def save_bound_header(client, dataset_id):
    resp = save_settings(
        client,
        dataset_id,
        source_url="https://data.example.com/export.csv",
        source_header_name="Authorization",
        source_header_value=HEADER_VALUE,
    )
    assert resp.status_code == 302


def test_header_binds_to_source_host(client, db, public_dns):
    dataset_id = make_dataset(db)
    save_bound_header(client, dataset_id)
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_host"] == "data.example.com"
    assert store.bound_source_header(settings) == ("Authorization", HEADER_VALUE)
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "bound to" in page and "data.example.com" in page
    assert "s3cr3t-source-key" not in page
    export = client.get("/account/export").get_data(as_text=True)
    assert "data.example.com" in export
    assert "s3cr3t-source-key" not in export


def test_same_host_url_change_keeps_header(client, db, public_dns):
    dataset_id = make_dataset(db)
    save_bound_header(client, dataset_id)
    resp = save_settings(
        client,
        dataset_id,
        source_url="https://data.example.com/other.csv",
        source_header_name="Authorization",
        source_header_value="",
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_value"] == HEADER_VALUE
    assert settings["source_header_host"] == "data.example.com"


def test_new_host_url_change_clears_header(client, db, public_dns):
    dataset_id = make_dataset(db)
    save_bound_header(client, dataset_id)
    resp = save_settings(
        client,
        dataset_id,
        source_url="https://other.example.net/export.csv",
        source_header_name="Authorization",
        source_header_value="",
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_name"] is None
    assert settings["source_header_value"] is None
    assert settings["source_header_host"] is None
    assert store.bound_source_header(settings) is None


def test_new_host_with_reentered_value_binds_new_host(client, db, public_dns):
    dataset_id = make_dataset(db)
    save_bound_header(client, dataset_id)
    resp = save_settings(
        client,
        dataset_id,
        source_url="https://other.example.net/export.csv",
        source_header_name="X-API-Key",
        source_header_value="new-host-key",
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_host"] == "other.example.net"
    assert store.bound_source_header(settings) == ("X-API-Key", "new-host-key")


def test_clearing_source_url_clears_header(client, db, public_dns):
    dataset_id = make_dataset(db)
    save_bound_header(client, dataset_id)
    resp = save_settings(
        client,
        dataset_id,
        source_url_clear="on",
        source_header_name="Authorization",
        source_header_value="",
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_url"] is None
    assert settings["source_header_value"] is None


def test_unbound_header_is_never_sent(client, db, public_dns):
    dataset_id = make_dataset(db)
    # Header saved before any source URL: stored but unbound.
    resp = save_settings(
        client,
        dataset_id,
        source_header_name="Authorization",
        source_header_value=HEADER_VALUE,
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_value"] == HEADER_VALUE
    assert settings["source_header_host"] is None
    assert store.bound_source_header(settings) is None
    # Setting a source URL without re-entering the value does not
    # silently bind the stored key to the new host.
    resp = save_settings(
        client,
        dataset_id,
        source_url="https://data.example.com/export.csv",
        source_header_name="Authorization",
        source_header_value="",
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_value"] is None
    assert store.bound_source_header(settings) is None


def test_bound_source_header_unit():
    base = {
        "source_url": "https://data.example.com/export.csv",
        "source_header_name": "Authorization",
        "source_header_value": HEADER_VALUE,
        "source_header_host": "data.example.com",
    }
    assert store.bound_source_header(base) == ("Authorization", HEADER_VALUE)
    for change in (
        {"source_url": "https://other.example.net/export.csv"},
        {"source_url": None},
        {"source_header_host": None},
        {"source_header_host": "other.example.net"},
        {"source_header_value": None},
    ):
        assert store.bound_source_header({**base, **change}) is None


def test_legacy_header_binds_on_migration(client, db, public_dns):
    dataset_id = make_dataset(db)
    # Simulate a pre-binding row: header saved, host column null.
    store.upsert_dataset_settings(
        db,
        dataset_id,
        {
            "source_url": "https://data.example.com/export.csv",
            "source_header_name": "Authorization",
            "source_header_value": HEADER_VALUE,
            "source_header_host": None,
        },
    )
    store.init_db(db)
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_host"] == "data.example.com"
    assert store.bound_source_header(settings) == ("Authorization", HEADER_VALUE)


# --- F3: PBKDF2 hardening ---


@pytest.fixture
def real_iterations(monkeypatch):
    """Restore production PBKDF2 cost (conftest lowers it)."""
    monkeypatch.setattr(auth, "ITERATIONS", 600_000)


def legacy_hash(password="password123"):
    salt = b"\x01" * 16
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, auth.LEGACY_ITERATIONS
    )
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def test_new_hash_format_carries_iterations(real_iterations):
    stored = auth.hash_password("password123")
    parts = stored.split("$")
    assert parts[0] == "pbkdf2_sha256"
    assert int(parts[1]) == auth.ITERATIONS == 600_000
    assert auth.verify_password("password123", stored) is True
    assert auth.verify_password("wrong-password", stored) is False
    assert auth.needs_rehash(stored) is False


def test_legacy_hash_verifies_and_needs_rehash(real_iterations):
    stored = legacy_hash()
    assert auth.verify_password("password123", stored) is True
    assert auth.verify_password("wrong-password", stored) is False
    assert auth.needs_rehash(stored) is True


def test_malformed_hashes_return_false(real_iterations):
    for stored in (
        "",
        "not-a-hash",
        "pbkdf2_sha256$xyz",
        "pbkdf2_sha256$abc$00$00",
        "pbkdf2_sha256$-5$00$00",
        "pbkdf2_sha256$600000$zz$00",
    ):
        assert auth.verify_password("anything", stored) is False
        assert auth.needs_rehash(stored) is True


def test_login_rehashes_legacy_hash(app, db, real_iterations):
    store.create_user(db, "legacy", legacy_hash())
    c = app.test_client()
    resp = c.post(
        "/login", data={"username": "legacy", "password": "password123"}
    )
    assert resp.status_code == 302
    upgraded = store.get_user(db, "legacy")["password_hash"]
    assert upgraded.split("$")[1] == str(auth.ITERATIONS)
    assert auth.needs_rehash(upgraded) is False
    # The upgraded hash keeps working for the next login.
    c.post("/logout")
    resp = c.post(
        "/login", data={"username": "legacy", "password": "password123"}
    )
    assert resp.status_code == 302


def test_failed_login_does_not_rehash(app, db):
    stored = legacy_hash()
    store.create_user(db, "legacy", stored)
    c = app.test_client()
    resp = c.post(
        "/login", data={"username": "legacy", "password": "wrong-password"}
    )
    assert resp.status_code == 200
    assert store.get_user(db, "legacy")["password_hash"] == stored


def test_unknown_user_login_runs_dummy_verify(app, db, monkeypatch):
    calls = []
    monkeypatch.setattr(auth, "verify_dummy", calls.append)
    c = app.test_client()
    resp = c.post(
        "/login", data={"username": "nosuchuser", "password": "password123"}
    )
    assert resp.status_code == 200
    assert b"Wrong username or password" in resp.data
    assert calls == ["password123"]


def test_contract_import_deep_nesting_is_400(client, db):
    deep = '{"contract": ' + '{"a": ' * 5000 + "1" + "}" * 5000 + "}"
    resp = client.post("/datasets/import-contract", data={"contract_json": deep})
    assert resp.status_code == 400
