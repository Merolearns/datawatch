"""Edge behavior: HTTPS redirect, security headers, error pages, copy.

The public host is datawatch.40.160.149.104.nip.io. Behind Caddy,
Flask sees plain HTTP plus X-Forwarded-Proto; the test client peer is
127.0.0.1, which stands in for the Caddy container.
"""

import io
import os
import re

import pytest

from app import create_app

PUBLIC_HOST = "datawatch.40.160.149.104.nip.io"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def public_get(client, path="/", proto="http", **kwargs):
    headers = {"Host": PUBLIC_HOST}
    if proto is not None:
        headers["X-Forwarded-Proto"] = proto
    return client.get(path, headers=headers, **kwargs)


# --- HTTPS redirect -------------------------------------------------------


def test_http_public_host_redirects_to_https(client):
    resp = public_get(client, "/check?template=infer", proto="http")
    assert resp.status_code == 301
    assert resp.location == f"https://{PUBLIC_HOST}/check?template=infer"


def test_http_public_post_redirects_308(client):
    resp = client.post(
        "/login",
        headers={"Host": PUBLIC_HOST, "X-Forwarded-Proto": "http"},
        data={"username": "x", "password": "y"},
    )
    assert resp.status_code == 308
    assert resp.location == f"https://{PUBLIC_HOST}/login"


def test_https_public_host_is_served(client):
    resp = public_get(client, "/", proto="https")
    assert resp.status_code == 200
    assert b"Free during beta" in resp.data


def test_public_host_without_forwarded_proto_redirects(client):
    # Direct plain-HTTP hit on the public name (no proxy): still redirect.
    resp = public_get(client, "/", proto=None)
    assert resp.status_code == 301
    assert resp.location == f"https://{PUBLIC_HOST}/"


def test_loopback_never_redirects(client):
    for host in ("127.0.0.1:5002", "localhost:5001"):
        resp = client.get(
            "/", headers={"Host": host, "X-Forwarded-Proto": "http"}
        )
        assert resp.status_code == 200


def test_healthz_never_redirects(client):
    resp = public_get(client, "/healthz", proto="http")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_unknown_host_is_not_canonicalized(client):
    resp = client.get(
        "/", headers={"Host": "example.org", "X-Forwarded-Proto": "http"}
    )
    assert resp.status_code == 200


def test_hsts_only_for_known_public_host(client):
    resp = client.get(
        "/", headers={"Host": "example.org", "X-Forwarded-Proto": "https"}
    )
    assert resp.status_code == 200
    assert "Strict-Transport-Security" not in resp.headers


def test_forwarded_proto_from_public_peer_is_not_trusted(client):
    # A spoofed X-Forwarded-Proto from a non-private peer must not stop
    # the redirect or earn HSTS.
    resp = client.get(
        "/",
        headers={"Host": PUBLIC_HOST, "X-Forwarded-Proto": "https"},
        environ_base={"REMOTE_ADDR": "8.8.8.8"},
    )
    assert resp.status_code == 301
    assert "Strict-Transport-Security" not in resp.headers


def test_forwarded_proto_first_value_wins(client):
    resp = public_get(client, "/", proto="https, http")
    assert resp.status_code == 200


def test_redirect_keeps_nonstandard_port(client, monkeypatch):
    monkeypatch.setenv("DATAWATCH_ALLOWED_HOSTS", "custom.example")
    resp = client.get(
        "/robots.txt",
        headers={"Host": "custom.example:8443", "X-Forwarded-Proto": "http"},
    )
    assert resp.status_code == 301
    assert resp.location == "https://custom.example:8443/robots.txt"


# --- Security headers -----------------------------------------------------


def assert_security_headers(resp, hsts):
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert resp.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    csp = resp.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "'unsafe-inline'" not in csp
    assert "'unsafe-eval'" not in csp
    if hsts:
        assert resp.headers["Strict-Transport-Security"].startswith("max-age=")
    else:
        assert "Strict-Transport-Security" not in resp.headers


def test_headers_on_public_pages(client):
    for path in ("/", "/check", "/login", "/privacy", "/terms"):
        assert_security_headers(public_get(client, path, proto="https"), hsts=True)


def test_headers_on_loopback_without_hsts(client):
    assert_security_headers(client.get("/"), hsts=False)
    assert_security_headers(client.get("/healthz"), hsts=False)


def test_headers_on_redirect_and_errors(client):
    assert_security_headers(public_get(client, "/", proto="http"), hsts=False)
    assert_security_headers(public_get(client, "/nope", proto="https"), hsts=True)


def test_csp_nonce_matches_inline_scripts(client):
    resp = client.post(
        "/check",
        data={
            "template": "infer",
            "file": (io.BytesIO(b"order_id,email\n1,a@x.com\n"), "data.csv"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    csp = resp.headers["Content-Security-Policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    body = resp.get_data(as_text=True)
    script_nonces = re.findall(r'<script nonce="([^"]+)">', body)
    # Download builder plus the measurement beacon, both nonced.
    assert len(script_nonces) == 2
    assert all(n == nonce for n in script_nonces)
    # No executable inline script without the nonce. External
    # same-origin scripts (static/app.js) ride script-src 'self'
    # and carry no nonce, keeping bodies byte-identical.
    for tag in re.findall(r"<script[^>]*>", body):
        if 'type="application/json"' in tag:
            continue
        if 'src="/static/' in tag:
            continue
        assert f'nonce="{nonce}"' in tag


def test_csp_nonce_is_fresh_per_request(client):
    nonces = set()
    for _ in range(3):
        csp = client.get("/").headers["Content-Security-Policy"]
        nonces.add(re.search(r"'nonce-([^']+)'", csp).group(1))
    assert len(nonces) == 3


def test_builder_script_has_nonce(client):
    client.post(
        "/register", data={"username": "builder", "password": "password123"}
    )
    resp = client.get("/datasets/new")
    assert resp.status_code == 200
    nonce = re.search(
        r"'nonce-([^']+)'", resp.headers["Content-Security-Policy"]
    ).group(1)
    assert f'<script nonce="{nonce}">' in resp.get_data(as_text=True)


# --- Error pages and favicon ----------------------------------------------


def test_custom_404_page(client):
    resp = client.get("/definitely-not-a-page")
    assert resp.status_code == 404
    body = resp.get_data(as_text=True)
    assert "Page not found" in body
    assert 'href="/"' in body
    assert "DataWatch" in body  # site chrome, not the Flask default page


def test_custom_413_page(client):
    resp = client.post(
        "/check",
        data=b"x" * (5 * 1024 * 1024 + 1),
        content_type="application/octet-stream",
    )
    assert resp.status_code == 413
    body = resp.get_data(as_text=True)
    assert "too large" in body
    assert "5 MB" in body


def test_api_413_stays_json(client):
    resp = client.post(
        "/api/datasets/1/ingest",
        data=b"x" * (5 * 1024 * 1024 + 1),
        content_type="text/csv",
    )
    assert resp.status_code in (401, 413)
    assert resp.is_json


def test_custom_500_page(app, client):
    app.config["PROPAGATE_EXCEPTIONS"] = False

    @app.route("/boom-for-test")
    def boom():
        raise RuntimeError("secret internals")

    resp = client.get("/boom-for-test")
    assert resp.status_code == 500
    body = resp.get_data(as_text=True)
    assert "Something went wrong" in body
    assert "secret internals" not in body
    assert_security_headers(resp, hsts=False)


def test_favicon(client):
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200
    assert resp.mimetype == "image/svg+xml"
    assert b"<svg" in resp.data
    landing = client.get("/").get_data(as_text=True)
    assert 'rel="icon"' in landing and "favicon.svg" in landing


def test_robots_and_sitemap_still_work(client):
    headers = {"Host": PUBLIC_HOST, "X-Forwarded-Proto": "https"}
    robots = client.get("/robots.txt", headers=headers)
    assert robots.status_code == 200
    assert b"Sitemap: https://" in robots.data
    sitemap = client.get("/sitemap.xml", headers=headers)
    assert sitemap.status_code == 200
    assert b"https://datawatch.40.160.149.104.nip.io/check" in sitemap.data
    assert b"http://datawatch" not in sitemap.data


# --- Truthful copy ----------------------------------------------------------

BANNED_CLAIMS = [
    "data observability",
    "straight from your inbox",
    "sends back a row-level fix list",
    "For teams checking",
    "check each new file against it on a schedule",
    "start watching a dataset",
    "Workspace:",
]


def test_no_overclaims_in_templates_or_readme():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    texts = {}
    templates = os.path.join(root, "templates")
    for name in os.listdir(templates):
        with open(os.path.join(templates, name), encoding="utf-8") as f:
            texts[name] = f.read()
    with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
        texts["README.md"] = f.read()
    for name, text in texts.items():
        for claim in BANNED_CLAIMS:
            assert claim not in text, f"{claim!r} still in {name}"


def test_landing_pricing_stays_labeled_planned(client):
    body = client.get("/").get_data(as_text=True)
    assert "Free during beta. Planned pricing." in body
    assert "nothing is charged today" in body
    assert "$29" in body and "$79" in body


def test_privacy_and_terms_cover_current_behavior(client):
    privacy = client.get("/privacy").get_data(as_text=True)
    for phrase in (
        "API keys as SHA-256 hashes",
        "Share links as token hashes",
        "webhook URL",
        "source URL",
        "github.com/Merolearns/datawatch/issues",
        "does not have a business contact address yet",
    ):
        assert phrase in privacy
    terms = client.get("/terms").get_data(as_text=True)
    for phrase in (
        "Keep your API keys secret",
        "Share links expose",
        "github.com/Merolearns/datawatch/issues",
        "Nothing is charged today",
    ):
        assert phrase in terms


# --- Accessibility structure ----------------------------------------------


def test_skip_link_and_nav_label(client):
    body = client.get("/").get_data(as_text=True)
    assert 'class="skip-link" href="#main"' in body
    assert 'id="main"' in body
    assert 'aria-label="Main"' in body


def test_table_headers_have_scope(client):
    client.post(
        "/register", data={"username": "scoped", "password": "password123"}
    )
    client.post(
        "/datasets/new",
        data={
            "dataset_name": "orders",
            "col_name": ["order_id"],
            "col_type": ["integer"],
            "col_required": ["yes"],
            "col_unique": ["yes"],
            "col_min": [""],
            "col_max": [""],
            "col_pattern": [""],
            "col_allowed": [""],
        },
    )
    for path in ("/", "/datasets/1", "/alerts"):
        body = client.get(path).get_data(as_text=True)
        bare = re.findall(r"<th>", body)
        assert not bare, f"bare <th> on {path}"
    # Dashboard and dataset always render tables; alerts only with alerts.
    for path in ("/", "/datasets/1"):
        body = client.get(path).get_data(as_text=True)
        assert 'scope="col"' in body


def test_dataset_run_form_has_labels(client):
    client.post(
        "/register", data={"username": "labeled", "password": "password123"}
    )
    client.post(
        "/datasets/new",
        data={
            "dataset_name": "orders",
            "col_name": ["order_id"],
            "col_type": ["integer"],
            "col_required": ["yes"],
            "col_unique": ["yes"],
            "col_min": [""],
            "col_max": [""],
            "col_pattern": [""],
            "col_allowed": [""],
        },
    )
    body = client.get("/datasets/1").get_data(as_text=True)
    assert '<label for="csv_file">' in body
    assert '<label for="csv_text">' in body


def test_builder_fields_have_accessible_names(client):
    client.post(
        "/register", data={"username": "builder2", "password": "password123"}
    )
    body = client.get("/datasets/new").get_data(as_text=True)
    for label in (
        "Column 1 name",
        "Column 1 type",
        "Column 1 required",
        "Column 1 unique",
        "Column 1 minimum",
        "Column 1 maximum",
        "Column 1 pattern",
        "Column 1 allowed values",
        "Column 2 name",
    ):
        assert f'aria-label="{label}"' in body
