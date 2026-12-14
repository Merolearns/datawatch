"""Track BI: create-token hardening.

Fingerprints stored with a claim are keyed HMACs now, with
legacy unkeyed claims still replaying during their seven-day
window. Invalid or unsigned tokens are logged without their
value and rate limited per account. Token signatures bind to
the account session epoch, so a password change kills
unclaimed tokens while claimed replays still answer.
Mismatch pages link to the created dataset with a button.
"""

import hashlib
import json
import re
import sqlite3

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
OTHER_CONTRACT = {
    "name": "Weekly orders",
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
    return client, db_path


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


def _dataset_ids(client):
    page = client.get("/").get_data(as_text=True)
    return sorted(set(re.findall(r'href="/datasets/(\d+)"', page)))


def _claims(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT dataset_id, fingerprint, kind "
            "FROM builder_create_tokens").fetchall()
    finally:
        conn.close()


def test_stored_fingerprint_is_keyed_and_replays(env):
    client, db_path = env
    token = _token(client.get("/").get_data(as_text=True))
    first = _import(client, token)
    assert first.status_code == 302
    claims = _claims(db_path)
    assert len(claims) == 1
    fingerprint = claims[0][1]
    assert fingerprint.startswith("v2:current:")
    legacy = hashlib.sha256(json.dumps(
        {"kind": "import", "name": CONTRACT["name"],
         "contract": CONTRACT},
        sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    assert fingerprint != legacy
    second = _import(client, token)
    assert second.status_code == 302
    assert "notice=already-imported" in second.location
    edited = _import(client, token, OTHER_CONTRACT)
    assert edited.status_code == 409
    assert len(_dataset_ids(client)) == 1


def test_legacy_claim_still_replays_during_transition(env):
    client, db_path = env
    token = _token(client.get("/").get_data(as_text=True))
    first = _import(client, token)
    dataset_id = int(first.location.rstrip("/").split("/")[-1])
    conn = sqlite3.connect(db_path)
    stored_name, stored_contract = conn.execute(
        "SELECT name, contract_json FROM datasets WHERE id = ?",
        (dataset_id,)).fetchone()
    legacy = hashlib.sha256(json.dumps(
        {"kind": "import", "name": stored_name,
         "contract": json.loads(stored_contract)},
        sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    conn.execute(
        "UPDATE builder_create_tokens SET fingerprint = ?",
        (legacy,))
    conn.commit()
    conn.close()
    second = _import(client, token)
    assert second.status_code == 302
    assert second.location.split("?")[0].endswith(
        f"/datasets/{dataset_id}")
    assert "notice=already-imported" in second.location
    edited = _import(client, token, OTHER_CONTRACT)
    assert edited.status_code == 409
    assert len(_dataset_ids(client)) == 1


def test_invalid_tokens_logged_and_rate_limited(env, caplog):
    client, db_path = env
    import logging

    with caplog.at_level(logging.WARNING):
        for attempt in range(store.INVALID_CREATE_TOKEN_LIMIT):
            resp = _import(client, f"bogus-token-{attempt}")
            assert resp.status_code == 302
        refused = _import(client, "bogus-token-final")
    assert refused.status_code == 429
    page = refused.get_data(as_text=True)
    assert "could not be verified" in page
    assert "nothing was imported" in page
    assert len(_dataset_ids(client)) == \
        store.INVALID_CREATE_TOKEN_LIMIT
    logged = "\n".join(
        record.getMessage() for record in caplog.records)
    assert "event=invalid_create_token" in logged
    assert "bogus-token" not in logged
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT COUNT(*) FROM create_token_invalid_attempts"
    ).fetchone()[0]
    conn.close()
    assert rows == store.INVALID_CREATE_TOKEN_LIMIT + 1


def test_epoch_binding_unit():
    token = store.issue_create_token("secret", 7, epoch="e:1")
    assert store.valid_create_token(
        "secret", 7, token, epoch="e:1") == token
    assert store.valid_create_token(
        "secret", 7, token, epoch="e:2") == ""
    assert store.valid_create_token("secret", 7, token) == ""


def test_password_change_kills_unclaimed_keeps_claimed(env):
    client, db_path = env
    claimed = _token(client.get("/").get_data(as_text=True))
    first = _import(client, claimed)
    assert first.status_code == 302
    unclaimed = _token(client.get("/").get_data(as_text=True))
    changed = client.post(
        "/account/password",
        data={"current_password": "password123",
              "new_password": "password456",
              "confirm_password": "password456"},
    )
    assert changed.status_code == 200
    # Claimed replay still answers after the change.
    replay = _import(client, claimed)
    assert replay.status_code == 302
    assert "notice=already-imported" in replay.location
    # The unclaimed pre-change token no longer validates as
    # a create capability: it creates without duplicate
    # protection, lands with an out-of-date notice, and is
    # not counted toward the invalid-token limit because it
    # was genuinely issued to this account.
    created = _import(client, unclaimed, OTHER_CONTRACT)
    assert created.status_code == 302
    assert "notice=unverified-form" in created.location
    page = client.get(created.location).get_data(as_text=True)
    assert "out of" in page and "date" in page
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT COUNT(*) FROM create_token_invalid_attempts"
    ).fetchone()[0]
    conn.close()
    assert rows == 0
    # A fresh token issued after the change validates cleanly.
    fresh = _token(client.get("/").get_data(as_text=True))
    assert _import(client, fresh).status_code == 302
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT COUNT(*) FROM create_token_invalid_attempts"
    ).fetchone()[0]
    conn.close()
    assert rows == 0


def test_mismatch_pages_link_to_created_dataset(env):
    client, _db_path = env
    token = _token(client.get("/").get_data(as_text=True))
    first = _import(client, token)
    dataset_id = first.location.rstrip("/").split("/")[-1]
    retry = _import(client, token, OTHER_CONTRACT)
    assert retry.status_code == 409
    page = retry.get_data(as_text=True)
    assert f'class="btn" href="/datasets/{dataset_id}"' in page
    assert "Open" in page
    # Clone mismatch links too.
    source = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    clone_token = _token(source)
    cloned = client.post(
        f"/datasets/{dataset_id}/clone",
        data={"new_name": "Copy one",
              "create_token": clone_token},
        follow_redirects=False)
    assert cloned.status_code == 302
    clone_id = cloned.location.rstrip("/").split("/")[-1]
    edited = client.post(
        f"/datasets/{dataset_id}/clone",
        data={"new_name": "Copy two",
              "create_token": clone_token})
    assert edited.status_code == 409
    assert f'class="btn" href="/datasets/{clone_id}"' in \
        edited.get_data(as_text=True)
