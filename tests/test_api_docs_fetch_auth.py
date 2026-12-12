"""Track G: public API docs page and authenticated source fetch."""

import pytest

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
    c.post("/register", data={"username": "owner", "password": "password123"})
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


# --- API docs page ---


def test_api_docs_page_renders_and_is_indexed(app):
    c = app.test_client()
    resp = c.get("/api-docs")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "API documentation" in page
    assert "/api/datasets/" in page and "Idempotency-Key" in page
    assert "dw_your_key_here" in page
    assert 'rel="canonical"' in page and "/api-docs" in page
    sitemap = c.get("/sitemap.xml").get_data(as_text=True)
    assert "/api-docs" in sitemap
    landing = c.get("/").get_data(as_text=True)
    assert 'href="/api-docs"' in landing


def test_api_docs_claims_match_code(app):
    page = app.test_client().get("/api-docs").get_data(as_text=True)
    # Runs history is session-authenticated today; docs must say so.
    assert "browser login session" in page
    assert "not available yet" in page
    # No invented endpoints.
    for invented in ("/api/v1", "GraphQL", "OAuth"):
        assert invented not in page


# --- Source auth header settings ---


def test_header_saved_masked_and_cleared(client, db, public_dns):
    dataset_id = make_dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={
            "source_url": "https://data.example.com/export.csv",
            "source_header_name": "Authorization",
            "source_header_value": HEADER_VALUE,
        },
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_name"] == "Authorization"
    assert settings["source_header_value"] == HEADER_VALUE
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "s3cr3t-source-key" not in page
    assert "Authorization" in page and "not encrypted at rest" in page
    # Export carries the name, never the value.
    export = client.get("/account/export").get_data(as_text=True)
    assert "s3cr3t-source-key" not in export
    assert "Authorization" in export
    # Blank value with same name keeps the saved value.
    client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"source_header_name": "Authorization", "source_header_value": ""},
    )
    assert store.get_dataset_settings(db, dataset_id)["source_header_value"] == HEADER_VALUE
    # Choosing no header clears both.
    client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"source_header_name": "", "source_header_value": ""},
    )
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_name"] is None
    assert settings["source_header_value"] is None


@pytest.mark.parametrize(
    "data",
    [
        {"source_header_name": "Cookie", "source_header_value": "x"},
        {"source_header_name": "Authorization", "source_header_value": ""},
        {"source_header_name": "X-API-Key", "source_header_value": "bad\r\nInjected: 1"},
        {"source_header_name": "X-API-Key", "source_header_value": "x" * 5000},
    ],
)
def test_header_validation(client, db, public_dns, data):
    dataset_id = make_dataset(db)
    resp = client.post(f"/datasets/{dataset_id}/recurring-settings", data=data)
    assert resp.status_code == 400
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_value"] is None


def test_header_deleted_with_dataset(client, db, public_dns):
    dataset_id = make_dataset(db)
    client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={
            "source_header_name": "X-API-Key",
            "source_header_value": HEADER_VALUE,
        },
    )
    user = store.get_user(db, "owner")
    assert store.delete_dataset(db, dataset_id, user["id"])
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_header_value"] is None


# --- Netguard header behavior ---


class FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read(self, n=-1):
        chunk, self.body = (self.body, b"") if n < 0 else (self.body[:n], self.body[n:])
        return chunk

    def close(self):
        pass


class FakeConnector:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, ip, host, timeout):
        connector = self

        class Conn:
            def request(self, method, target, body=None, headers=None):
                connector.calls.append({"host": host, "headers": headers})

            def getresponse(self):
                return connector.responses.pop(0)

            def close(self):
                pass

        return Conn()


def public_resolver(host, port, type=None):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


def test_fetch_sends_header_to_source_host():
    conn = FakeConnector(FakeResp(200, {"Content-Type": "text/csv"}, b"a,b\n1,2\n"))
    body, _ = netguard.fetch_https_file(
        "https://data.example.com/x.csv",
        resolver=public_resolver,
        connector=conn,
        extra_header=("Authorization", HEADER_VALUE),
    )
    assert body == b"a,b\n1,2\n"
    assert conn.calls[0]["headers"]["Authorization"] == HEADER_VALUE


def test_fetch_strips_header_on_cross_host_redirect():
    conn = FakeConnector(
        FakeResp(302, {"Location": "https://cdn.other.example/x.csv"}),
        FakeResp(200, {"Content-Type": "text/csv"}, b"a,b\n1,2\n"),
    )
    netguard.fetch_https_file(
        "https://data.example.com/x.csv",
        resolver=public_resolver,
        connector=conn,
        extra_header=("X-API-Key", "key123"),
    )
    assert conn.calls[0]["headers"]["X-API-Key"] == "key123"
    assert "X-API-Key" not in conn.calls[1]["headers"]


def test_fetch_keeps_header_on_same_host_redirect():
    conn = FakeConnector(
        FakeResp(302, {"Location": "https://data.example.com/y.csv"}),
        FakeResp(200, {"Content-Type": "text/csv"}, b"a,b\n1,2\n"),
    )
    netguard.fetch_https_file(
        "https://data.example.com/x.csv",
        resolver=public_resolver,
        connector=conn,
        extra_header=("X-API-Key", "key123"),
    )
    assert conn.calls[1]["headers"]["X-API-Key"] == "key123"


@pytest.mark.parametrize(
    "header",
    [
        ("Cookie", "x"),
        ("Authorization", ""),
        ("Authorization", "bad\r\nInjected: 1"),
        ("Authorization", "x" * 5000),
    ],
)
def test_fetch_rejects_bad_header(header):
    with pytest.raises(netguard.NetGuardError):
        netguard.fetch_https_file(
            "https://data.example.com/x.csv",
            resolver=public_resolver,
            connector=FakeConnector(),
            extra_header=header,
        )
