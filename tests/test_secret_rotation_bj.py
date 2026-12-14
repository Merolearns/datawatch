"""Track BJ: secret rotation and conflict recovery.

Tokens and claim fingerprints carry a key id; the previous
secret verifies during a rotation window so an identical
retry still replays, while new tokens and claims always use
the current key. Legacy unkeyed fingerprints stop being
accepted at a fixed sunset. Import conflicts hand the
pasted contract back, and builder conflicts keep entries.
"""

import json
import re
import sqlite3
from datetime import datetime, timedelta

import pytest

import store
from app import create_app

CONTRACT = {
    "name": "Weekly orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True},
    ],
}
EDITED = {
    "name": "Edited orders BJ",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}


@pytest.fixture
def env(tmp_path):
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


def _token(page):
    match = re.search(r'name="create_token" value="([^"]+)"', page)
    assert match, "form carries no create token"
    return match.group(1)


def _import(client, token, contract=CONTRACT):
    return client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(contract),
              "create_token": token},
        follow_redirects=False,
    )


def _claims(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT dataset_id, fingerprint, kind "
            "FROM builder_create_tokens").fetchall()
    finally:
        conn.close()


def test_token_carries_key_id_and_previous_verifies():
    old = store.issue_create_token(
        "old-secret", 7, epoch="e:1", key_id="k2026")
    assert old.endswith(".k2026")
    # After rotation the old token verifies only when the
    # previous secret is configured under its key id.
    assert store.valid_create_token(
        "new-secret", 7, old, epoch="e:1") == ""
    assert store.valid_create_token(
        "new-secret", 7, old, epoch="e:1",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026") == old
    # Swapping the key id to point at the current secret
    # breaks the signature, which covers the id.
    swapped = old.rsplit(".", 1)[0] + ".k2027"
    assert store.valid_create_token(
        "new-secret", 7, swapped, epoch="e:1",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026") == ""
    # New tokens always carry the current key id.
    fresh = store.issue_create_token(
        "new-secret", 7, epoch="e:1", key_id="k2027")
    assert fresh.endswith(".k2027")
    # Unknown or stripped key ids fail closed, never fall
    # back to trying every configured secret.
    unknown = old.rsplit(".", 1)[0] + ".k1999"
    assert store.valid_create_token(
        "new-secret", 7, unknown, epoch="e:1",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026") == ""
    stripped = old.rsplit(".", 1)[0]
    assert store.valid_create_token(
        "new-secret", 7, stripped, epoch="e:1",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026") == ""


def test_rotation_replay_and_new_claims_use_current_key(env):
    _app, _client, db_path = env
    user_id = 1
    token = store.issue_create_token(
        "old-secret", user_id, key_id="k2026")
    dataset_id, state = store.create_dataset_once(
        db_path, user_id, CONTRACT["name"], CONTRACT, token,
        kind="import", secret="old-secret", key_id="k2026")
    assert state == "created"
    assert _claims(db_path)[0][1].startswith("v2:k2026:")
    # Rotate: identical retry replays via the previous key,
    # an edited retry still conflicts.
    again, state = store.create_dataset_once(
        db_path, user_id, CONTRACT["name"], CONTRACT, token,
        kind="import", secret="new-secret",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026")
    assert (again, state) == (dataset_id, "replay")
    _other, state = store.create_dataset_once(
        db_path, user_id, EDITED["name"], EDITED, token,
        kind="import", secret="new-secret",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026")
    assert state == "mismatch"
    # Without the previous secret the identical retry reads
    # as a mismatch, never a silent second create.
    _other, state = store.create_dataset_once(
        db_path, user_id, CONTRACT["name"], CONTRACT, token,
        kind="import", secret="new-secret", key_id="k2027")
    assert state == "mismatch"
    # A new claim after rotation stores the current key id.
    token2 = store.issue_create_token(
        "new-secret", user_id, key_id="k2027")
    _id2, state = store.create_dataset_once(
        db_path, user_id, EDITED["name"], EDITED, token2,
        kind="import", secret="new-secret",
        previous_secret="old-secret", key_id="k2027",
        previous_key_id="k2026")
    assert state == "created"
    fingerprints = [row[1] for row in _claims(db_path)]
    assert any(fp.startswith("v2:k2027:")
               for fp in fingerprints)


def test_app_rotation_drill_replays_import(env):
    app, client, _db_path = env
    page = client.get("/").get_data(as_text=True)
    token = _token(page)
    first = _import(client, token)
    assert first.status_code == 302
    # Operator rotation: new current secret and key id, old
    # pair kept as previous for the window.
    app.config["SECRET_KEY_PREVIOUS"] = app.config["SECRET_KEY"]
    app.config["SECRET_KEY_PREVIOUS_ID"] = \
        app.config["SECRET_KEY_ID"]
    app.config["SECRET_KEY"] = "rotated-secret-value"
    app.config["SECRET_KEY_ID"] = "k2027"
    # The session cookie was signed with the old secret, so
    # rotation signs everyone out; the retry happens after
    # signing in again, as in the real drill.
    client.post(
        "/login",
        data={"username": "tester",
              "password": "password123"},
        follow_redirects=True)
    retry = _import(client, token)
    assert retry.status_code == 302
    assert "notice=already-imported" in retry.location
    assert retry.location.split("?")[0] == \
        first.location.split("?")[0]
    # Fresh forms carry the new key id.
    page = client.get("/").get_data(as_text=True)
    assert _token(page).endswith(".k2027")


def test_legacy_fingerprint_sunset_both_sides(env):
    _app, _client, db_path = env
    sunset = store.LEGACY_FINGERPRINT_SUNSET
    assert store.legacy_fingerprint_accepted(
        sunset - timedelta(seconds=1))
    assert not store.legacy_fingerprint_accepted(sunset)
    assert not store.legacy_fingerprint_accepted(
        sunset + timedelta(days=1))
    # A legacy claim (no secret at record time) replays
    # before the sunset and conflicts after it.
    token = store.issue_create_token("any-secret", 1)
    dataset_id, state = store.create_dataset_once(
        db_path, 1, CONTRACT["name"], CONTRACT, token,
        kind="import")
    assert state == "created"
    assert ":" not in _claims(db_path)[0][1]
    again, state = store.create_dataset_once(
        db_path, 1, CONTRACT["name"], CONTRACT, token,
        kind="import", secret="current-secret",
        now=sunset - timedelta(days=1))
    assert (again, state) == (dataset_id, "replay")
    _other, state = store.create_dataset_once(
        db_path, 1, CONTRACT["name"], CONTRACT, token,
        kind="import", secret="current-secret",
        now=sunset + timedelta(days=1))
    assert state == "mismatch"
    assert isinstance(sunset, datetime)
    assert sunset.tzinfo is not None


def test_import_conflict_preserves_pasted_text(env):
    _app, client, _db_path = env
    token = _token(client.get("/").get_data(as_text=True))
    assert _import(client, token).status_code == 302
    conflict = _import(client, token, EDITED)
    assert conflict.status_code == 409
    body = conflict.get_data(as_text=True)
    # The edited contract is back in the textarea, ready to
    # submit as a separate dataset with the fresh token.
    assert "Edited orders BJ" in body
    textarea = re.search(
        r'id="contract_json"[^>]*>(.*?)</textarea>',
        body, re.S)
    assert textarea and "Edited orders BJ" in textarea.group(1)
    # A parse error also hands the pasted text back.
    bad = client.post(
        "/datasets/import-contract",
        data={"contract_json": "{not json BJ marker",
              "create_token": _token(body)},
        follow_redirects=False)
    assert bad.status_code == 400
    assert "BJ marker" in bad.get_data(as_text=True)
    # Pasted markup cannot break out of the textarea.
    hostile = client.post(
        "/datasets/import-contract",
        data={"contract_json":
              "</textarea><script>BJxss</script>",
              "create_token": _token(body)},
        follow_redirects=False)
    hostile_body = hostile.get_data(as_text=True)
    assert "</textarea><script>BJxss" not in hostile_body
    assert "BJxss" in hostile_body


def test_builder_conflict_preserves_entries(env):
    _app, client, _db_path = env
    token = _token(
        client.get("/datasets/new").get_data(as_text=True))
    form = {
        "dataset_name": "orders",
        "col_name": ["order_id"], "col_type": ["integer"],
        "col_required": ["yes"], "col_unique": ["yes"],
        "col_min": [""], "col_max": [""],
        "col_pattern": [""], "col_allowed": [""],
        "create_token": token,
    }
    created = client.post(
        "/datasets/new", data=form, follow_redirects=False)
    assert created.status_code == 302
    edited = dict(form)
    edited["dataset_name"] = "edited orders BJ"
    edited["col_name"] = ["edited_column_bj"]
    conflict = client.post(
        "/datasets/new", data=edited, follow_redirects=False)
    assert conflict.status_code == 409
    body = conflict.get_data(as_text=True)
    assert "edited orders BJ" in body
    assert "edited_column_bj" in body
