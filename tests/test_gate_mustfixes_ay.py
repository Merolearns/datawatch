"""Track AY: launch-gate must-fixes.

Covers per-IP login throttling layered on the pair lock,
session-expiry return path, builder draft safety wiring, the
accessibility statement, age/license drafts, and the CI gates
that run inside the suite (dependency audit on runners, internal
link checker, page-weight budget, SHA-pin document drift guard).
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app import create_app

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "correct-horse-9"


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def register(client, username="victim"):
    resp = client.post(
        "/register", data={"username": username, "password": PASSWORD})
    assert resp.status_code == 302
    client.post("/logout")


def login(client, username="victim", password=PASSWORD, ip=None):
    kwargs = {}
    if ip:
        kwargs["environ_base"] = {"REMOTE_ADDR": ip}
    return client.post(
        "/login", data={"username": username, "password": password},
        **kwargs)


def fail(client, username="victim", ip=None):
    resp = login(client, username, "wrongpass", ip=ip)
    assert resp.status_code == 200
    assert b"Wrong username or password." in resp.data


# --- Per-IP login throttling ---

def test_attacker_ip_cannot_lock_victim_out(app, client):
    register(client)
    for _ in range(5):
        fail(client, ip="203.0.113.9")
    # The attacker address is locked for this username...
    assert login(client, ip="203.0.113.9").status_code == 429
    # ...but the victim at another address still gets in.
    assert login(client, ip="198.51.100.4").status_code == 302


def test_per_ip_cap_stops_username_spraying(app, client):
    register(client)
    # 30 failures from one address across distinct usernames.
    for i in range(30):
        fail(client, username=f"ghost{i}", ip="203.0.113.9")
    # Even correct credentials from that address are throttled,
    # with the same wording as any other lock.
    resp = login(client, ip="203.0.113.9")
    assert resp.status_code == 429
    assert b"Too many failed login attempts. Try again in 15 minutes." in resp.data
    # A clean address is unaffected.
    assert login(client, ip="198.51.100.4").status_code == 302


def test_unknown_username_lock_wording_matches(app, client):
    for _ in range(5):
        fail(client, username="nosuchuser", ip="203.0.113.9")
    resp = login(client, username="nosuchuser", ip="203.0.113.9")
    assert resp.status_code == 429
    assert b"Too many failed login attempts. Try again in 15 minutes." in resp.data


def test_forwarded_for_only_trusted_from_private_peer(app, client):
    register(client)
    # Behind Caddy (private peer), X-Forwarded-For keys the throttle.
    for _ in range(5):
        resp = client.post(
            "/login",
            data={"username": "victim", "password": "wrongpass"},
            headers={"X-Forwarded-For": "203.0.113.9"},
            environ_base={"REMOTE_ADDR": "172.18.0.2"},
        )
        assert resp.status_code == 200
    locked = client.post(
        "/login",
        data={"username": "victim", "password": PASSWORD},
        headers={"X-Forwarded-For": "203.0.113.9"},
        environ_base={"REMOTE_ADDR": "172.18.0.2"},
    )
    assert locked.status_code == 429
    # A direct public peer cannot spoof a fresh key per attempt:
    # rotating the header does not reset its pair lock.
    for _ in range(5):
        resp = client.post(
            "/login",
            data={"username": "victim", "password": "wrongpass"},
            headers={"X-Forwarded-For": "10.0.0.1"},
            environ_base={"REMOTE_ADDR": "203.0.113.50"},
        )
        assert resp.status_code == 200
    spoofed = client.post(
        "/login",
        data={"username": "victim", "password": PASSWORD},
        headers={"X-Forwarded-For": "10.0.0.2"},
        environ_base={"REMOTE_ADDR": "203.0.113.50"},
    )
    assert spoofed.status_code == 429


# --- Session expiry return path ---

def test_login_required_preserves_return_path(app, client):
    resp = client.get("/datasets/new")
    assert resp.status_code == 302
    assert "/login?next=" in resp.headers["Location"]
    assert "datasets" in resp.headers["Location"]


def test_login_honors_safe_next_and_rejects_external(app, client):
    register(client)
    resp = client.post(
        "/login?next=/datasets/new",
        data={"username": "victim", "password": PASSWORD})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/datasets/new")
    client.post("/logout")
    for evil in ("https://evil.example/", "//evil.example/",
                 "/\\evil.example", "/%2f%2fevil.example",
                 "/%5cevil.example", "%09//evil.example", "/logout"):
        resp = client.post(
            "/login",
            query_string={"next": evil},
            data={"username": "victim", "password": PASSWORD})
        assert resp.status_code == 302
        assert "evil.example" not in resp.headers["Location"]
        client.post("/logout")


# --- Builder draft safety wiring ---

def test_builder_draft_script_wired(app, client):
    register(client)
    login(client)
    page = client.get("/datasets/new")
    assert page.status_code == 200
    assert b'id="contract-builder"' in page.data
    assert b"builder-draft.js" in page.data
    script = (ROOT / "static" / "builder-draft.js").read_text()
    assert "beforeunload" in script
    assert "localStorage" in script
    assert "Restore draft" in script
    assert "Discard draft" in script
    # Draft is browser-local only; the script never posts it.
    assert "fetch(" not in script
    assert "XMLHttpRequest" not in script


# --- Accessibility statement and legal drafts ---

def test_accessibility_page_truthful(app, client):
    resp = client.get("/accessibility")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "Keyboard" in body
    assert "forced-colors" in body.lower()
    # Limits are stated, not hidden.
    assert "screen-reader" in body
    assert "not yet" in body
    # Linked from the footer and the sitemap.
    assert b'href="/accessibility"' in client.get("/").data
    assert b"/accessibility" in client.get("/sitemap.xml").data


def test_age_draft_and_license_draft_marked(app, client):
    terms = client.get("/terms").data.decode()
    assert "Age requirement (draft)" in terms
    assert "18 years" in terms
    assert "pending attorney review" in terms
    draft = (ROOT / "LICENSE-DRAFT.md").read_text()
    assert "not in effect" in draft
    assert "grants no rights" in draft
    # No LICENSE file: the draft must not silently take effect.
    assert not (ROOT / "LICENSE").exists()


# --- CI gates inside the suite ---

PUBLIC_PAGES = [
    "/", "/check", "/examples", "/api-docs", "/changelog",
    "/privacy", "/terms", "/accessibility", "/login", "/register",
]

# Lighthouse-style deterministic budget: HTML per page, and the
# shared CSS+JS every page loads. Generous headroom over current
# sizes; the point is catching bloat and third-party requests.
HTML_BUDGET = 200_000
SHARED_ASSET_BUDGET = 200_000


def test_public_pages_links_resolve_and_budget(app, client):
    seen = set()
    for page in PUBLIC_PAGES:
        resp = client.get(page)
        assert resp.status_code == 200, page
        assert len(resp.data) <= HTML_BUDGET, page
        html = resp.data.decode()
        # No external resources: scripts, styles, images stay local.
        for tag in re.findall(r'<(?:script|link|img)[^>]*>', html):
            if 'rel="canonical"' in tag or 'rel="alternate"' in tag:
                continue  # metadata, not a loaded resource
            match = re.search(r'(?:src|href)="(https?://[^"]+)"', tag)
            if match:
                raise AssertionError(
                    f"{page} loads external {match.group(1)}")
        for href in re.findall(r'href="([^"]+)"', html):
            if href.startswith("http://"):
                raise AssertionError(f"{page} links insecure {href}")
            if href.startswith("https://") or href.startswith("mailto:"):
                continue
            path = href.split("#")[0].split("?")[0]
            if path and path not in seen:
                seen.add(path)
    for path in sorted(seen):
        resp = client.get(path)
        assert resp.status_code in (200, 302), f"broken link {path}"
    shared = sum(
        (ROOT / "static" / name).stat().st_size
        for name in ("style.css", "app.js"))
    assert shared <= SHARED_ASSET_BUDGET


def test_sha_pin_document_covers_workflows():
    doc = (ROOT / "docs" / "ci-hardening.md").read_text()
    pins = re.findall(r"uses: ([\w./-]+)@([0-9a-f]{40})", doc)
    assert pins, "no SHA pins documented"
    documented = {name for name, _ in pins}
    for workflow in (ROOT / ".github" / "workflows").glob("*.yml"):
        for action in re.findall(r"uses: ([\w./-]+)@", workflow.read_text()):
            assert action in documented, (
                f"{workflow.name} uses {action}, missing from "
                "docs/ci-hardening.md SHA pins")


def test_dependency_audit_gate():
    """pip-audit on runners; opt-in locally (needs network)."""
    if os.environ.get("CI") != "true" and \
            os.environ.get("DATAWATCH_DEP_AUDIT") != "1":
        pytest.skip("dependency audit runs in CI or DATAWATCH_DEP_AUDIT=1")
    install = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-q", "pip-audit==2.9.0"],
        capture_output=True, text=True, timeout=300)
    assert install.returncode == 0, install.stderr[-2000:]
    audit = subprocess.run(
        [sys.executable, "-m", "pip_audit", "-r", "requirements.txt"],
        capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert audit.returncode == 0, audit.stdout[-2000:] + audit.stderr[-2000:]


def test_forwarded_for_spoofed_first_entry_ignored(app, client):
    register(client)
    # Client-supplied first entry rotates; proxy-appended last
    # entry is stable, so the pair lock still bites.
    for i in range(5):
        resp = client.post(
            "/login",
            data={"username": "victim", "password": "wrongpass"},
            headers={"X-Forwarded-For": f"10.9.9.{i}, 203.0.113.9"},
            environ_base={"REMOTE_ADDR": "172.18.0.2"},
        )
        assert resp.status_code == 200
    locked = client.post(
        "/login",
        data={"username": "victim", "password": PASSWORD},
        headers={"X-Forwarded-For": "10.9.9.99, 203.0.113.9"},
        environ_base={"REMOTE_ADDR": "172.18.0.2"},
    )
    assert locked.status_code == 429


def test_ipv6_rotation_buckets_by_prefix(app, client):
    register(client)
    for i in range(5):
        resp = login(client, "victim", "wrongpass",
                     ip=f"2001:db8:abcd:12::{i + 1}")
        assert resp.status_code == 200
    # A fresh address in the same /64 shares the pair lock.
    assert login(client, ip="2001:db8:abcd:12::ffff").status_code == 429
    # A different /64 does not.
    assert login(client, ip="2001:db8:abcd:99::1").status_code == 302
