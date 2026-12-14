"""Track BN: key config validation and token format sunset.

Invalid or duplicate configured key ids refuse startup with
a plain operator message instead of silently breaking token
verification. Pre-key-id three-part create tokens stop
verifying at the legacy sunset, aligned with the legacy
fingerprint sunset. Import refusals name the uploaded file.
"""

import io
import json
import re
import time
from datetime import timedelta

import pytest

import store
from app import create_app

CONTRACT = {
    "name": "Weekly orders BN",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}
EDITED = {
    "name": "Edited orders BN",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    db_path = str(tmp_path / "test.db")
    app = create_app(db_path=db_path)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post(
        "/register",
        data={"username": "tester", "password": "password123"},
        follow_redirects=True,
    )
    return app, client, db_path


def _start(tmp_path, monkeypatch, **config):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    for name in ("DATAWATCH_SECRET_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS",
                 "DATAWATCH_SECRET_PREVIOUS_KEY_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    return create_app(db_path=str(tmp_path / "start.db"))


def test_startup_refuses_invalid_current_key_id(
        tmp_path, monkeypatch):
    for bad in ("has space", "has.dot", "x" * 33,
                "slash/id"):
        with pytest.raises(RuntimeError) as caught:
            _start(tmp_path, monkeypatch,
                   DATAWATCH_SECRET_KEY_ID=bad)
        assert "DATAWATCH_SECRET_KEY_ID" in str(caught.value)
        assert "Refusing to start" in str(caught.value)


def test_startup_refuses_duplicate_and_invalid_previous(
        tmp_path, monkeypatch):
    with pytest.raises(RuntimeError) as caught:
        _start(tmp_path, monkeypatch,
               DATAWATCH_SECRET_KEY_ID="k2027",
               DATAWATCH_SECRET_PREVIOUS="old-secret",
               DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2027")
    assert "matches" in str(caught.value)
    with pytest.raises(RuntimeError) as caught:
        _start(tmp_path, monkeypatch,
               DATAWATCH_SECRET_KEY_ID="k2027",
               DATAWATCH_SECRET_PREVIOUS="old-secret",
               DATAWATCH_SECRET_PREVIOUS_KEY_ID="bad id!")
    assert "DATAWATCH_SECRET_PREVIOUS_KEY_ID" in str(
        caught.value)


def test_startup_accepts_valid_and_unset_previous(
        tmp_path, monkeypatch):
    app = _start(tmp_path, monkeypatch,
                 DATAWATCH_SECRET_KEY_ID="k2027",
                 DATAWATCH_SECRET_PREVIOUS="old-secret",
                 DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026")
    assert app.config["SECRET_KEY_ID"] == "k2027"
    # A previous label with no previous secret labels
    # nothing, so it is not judged.
    app = _start(tmp_path, monkeypatch,
                 DATAWATCH_SECRET_PREVIOUS_KEY_ID="bad id!")
    assert app is not None
    # Defaults start clean, and blank labels mean unset
    # (deploy templates often define variables empty).
    assert _start(tmp_path, monkeypatch) is not None
    app = _start(tmp_path, monkeypatch,
                 DATAWATCH_SECRET_KEY_ID="",
                 DATAWATCH_SECRET_PREVIOUS_KEY_ID="  ")
    assert app.config["SECRET_KEY_ID"] == "current"


def test_three_part_token_sunset_both_sides():
    issued = str(int(time.time()))
    raw = "legacyrawtokenvalue"
    sig = store._create_token_sig(
        "secret", 7, "e:1", issued, raw)
    token = f"{issued}.{raw}.{sig}"
    sunset = store.LEGACY_TOKEN_SUNSET
    assert sunset == store.LEGACY_FINGERPRINT_SUNSET
    assert store.legacy_token_accepted(
        sunset - timedelta(seconds=1))
    assert not store.legacy_token_accepted(sunset)
    assert store.valid_create_token(
        "secret", 7, token, epoch="e:1",
        now=sunset - timedelta(seconds=1)) == token
    assert store.valid_create_token(
        "secret", 7, token, epoch="e:1", now=sunset) == ""
    assert store.valid_create_token(
        "secret", 7, token, epoch="e:1",
        now=sunset + timedelta(days=30)) == ""
    # Rewrapping cannot dodge the sunset: the key-id
    # signature domain differs, so a three-part token with
    # an id appended never verifies, and stripping the id
    # off a key-id token fails after the sunset too.
    assert store.valid_create_token(
        "secret", 7, token + ".current", epoch="e:1",
        now=sunset - timedelta(seconds=1)) == ""
    # Key-id tokens are unaffected by the sunset.
    fresh = store.issue_create_token(
        "secret", 7, epoch="e:1", key_id="k2027")
    assert store.valid_create_token(
        "secret", 7, fresh, epoch="e:1", key_id="k2027",
        now=sunset + timedelta(days=30)) == fresh
    stripped = fresh.rsplit(".", 1)[0]
    assert store.valid_create_token(
        "secret", 7, stripped, epoch="e:1",
        now=sunset + timedelta(days=30)) == ""


def _token(page):
    match = re.search(r'name="create_token" value="([^"]+)"', page)
    assert match, "form carries no create token"
    return match.group(1)


def test_import_conflict_names_uploaded_file_escaped(env):
    _app, client, _db_path = env
    page = client.get("/").get_data(as_text=True)
    token = _token(page)
    name = 'weekly <script>alert(1) orders.json'
    first = client.post(
        "/datasets/import-contract",
        data={
            "create_token": token,
            "contract_file": (
                io.BytesIO(json.dumps(CONTRACT).encode()), name),
        },
        content_type="multipart/form-data",
    )
    assert first.status_code == 302
    # Edited retry from a file conflicts and names the file,
    # escaped, with choose-again wording.
    retry = client.post(
        "/datasets/import-contract",
        data={
            "create_token": token,
            "contract_file": (
                io.BytesIO(json.dumps(EDITED).encode()), name),
        },
        content_type="multipart/form-data",
    )
    assert retry.status_code == 409
    body = retry.get_data(as_text=True)
    assert "weekly &lt;script&gt;alert(1) orders.json" in body
    assert "<script>alert(1) orders" not in body
    assert "choose a file again" in body


def test_import_parse_error_names_uploaded_file(env):
    _app, client, _db_path = env
    page = client.get("/").get_data(as_text=True)
    token = _token(page)
    resp = client.post(
        "/datasets/import-contract",
        data={
            "create_token": token,
            "contract_file": (
                io.BytesIO(b"not json"), "broken-contract.json"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    body = resp.get_data(as_text=True)
    assert "broken-contract.json" in body
    assert "choose a file again" in body
    # A pasted import shows no filename line.
    resp = client.post(
        "/datasets/import-contract",
        data={"create_token": token,
              "contract_json": "not json"},
    )
    assert resp.status_code == 400
    assert "You chose" not in resp.get_data(as_text=True)
