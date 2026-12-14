"""Track BF: contract import and clone idempotency.

The import and clone forms carry the same signed one-time
create token as the builder (track BD): a double submit, or
a retry after the success response was lost, lands on the
dataset the first submit created instead of making a second
copy. Edited retries are a 409 conflict, a deleted original
is gone and never auto-recreated, and the already-saved
notice takes focus for keyboard users.
"""

import json
import re
from pathlib import Path

import pytest

from app import create_app

ROOT = Path(__file__).resolve().parent.parent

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
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "tester", "password": "password123"},
        follow_redirects=True,
    )
    return client


def _token(page):
    match = re.search(r'name="create_token" value="([^"]+)"', page)
    assert match, "form carries no create token"
    return match.group(1)


def _dataset_ids(client):
    page = client.get("/").get_data(as_text=True)
    return sorted(set(re.findall(r'href="/datasets/(\d+)"', page)))


def _import(client, token, contract=CONTRACT):
    return client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(contract),
              "create_token": token},
        follow_redirects=False,
    )


def _make_dataset(client):
    resp = _import(client, _token(
        client.get("/").get_data(as_text=True)))
    assert resp.status_code == 302
    return resp.location.rstrip("/").split("/")[-1]


def test_import_double_submit_creates_one_dataset(authed):
    token = _token(authed.get("/").get_data(as_text=True))
    first = _import(authed, token)
    assert first.status_code == 302
    second = _import(authed, token)
    assert second.status_code == 302
    assert second.location.split("?")[0] == \
        first.location.split("?")[0]
    assert "notice=already-imported" in second.location
    assert len(_dataset_ids(authed)) == 1
    page = authed.get(second.location).get_data(as_text=True)
    assert "Already imported" in page
    assert "no duplicate" in page


def test_import_edited_retry_is_conflict(authed):
    token = _token(authed.get("/").get_data(as_text=True))
    assert _import(authed, token).status_code == 302
    retry = _import(authed, token, OTHER_CONTRACT)
    assert retry.status_code == 409
    page = retry.get_data(as_text=True)
    assert "already submitted" in page
    assert "nothing was imported" in page
    assert len(_dataset_ids(authed)) == 1
    # The conflict page carries a fresh token; an explicit
    # resubmit creates the separate dataset.
    fresh = _token(page)
    assert fresh != token
    created = _import(authed, fresh, OTHER_CONTRACT)
    assert created.status_code == 302
    assert len(_dataset_ids(authed)) == 2


def test_import_replay_after_delete_never_recreates(authed):
    token = _token(authed.get("/").get_data(as_text=True))
    first = _import(authed, token)
    dataset_id = first.location.rstrip("/").split("/")[-1]
    authed.post(f"/datasets/{dataset_id}/delete",
                follow_redirects=True)
    assert _dataset_ids(authed) == []
    replay = _import(authed, token)
    assert replay.status_code == 409
    page = replay.get_data(as_text=True)
    assert "has since been deleted" in page
    assert "nothing was restored" in page
    assert _dataset_ids(authed) == []
    created = _import(authed, _token(page))
    assert created.status_code == 302
    assert len(_dataset_ids(authed)) == 1


def test_import_unsigned_token_never_binds(authed):
    for _ in range(2):
        resp = _import(authed, "planted.token")
        assert resp.status_code == 302
        assert "notice=already" not in resp.location
    assert len(_dataset_ids(authed)) == 2


def test_clone_double_submit_creates_one_copy(authed):
    source_id = _make_dataset(authed)
    page = authed.get(f"/datasets/{source_id}").get_data(
        as_text=True)
    token = _token(page)
    form = {"new_name": "Client B orders", "create_token": token}
    first = authed.post(f"/datasets/{source_id}/clone",
                        data=form, follow_redirects=False)
    assert first.status_code == 302
    second = authed.post(f"/datasets/{source_id}/clone",
                         data=form, follow_redirects=False)
    assert second.status_code == 302
    assert second.location.split("?")[0] == \
        first.location.split("?")[0]
    assert "notice=already-cloned" in second.location
    assert len(_dataset_ids(authed)) == 2


def test_clone_edited_retry_is_conflict(authed):
    source_id = _make_dataset(authed)
    token = _token(authed.get(
        f"/datasets/{source_id}").get_data(as_text=True))
    first = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Copy one", "create_token": token},
        follow_redirects=False)
    assert first.status_code == 302
    retry = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Copy two", "create_token": token})
    assert retry.status_code == 409
    page = retry.get_data(as_text=True)
    assert "already submitted" in page
    assert "nothing was cloned" in page
    assert len(_dataset_ids(authed)) == 2
    fresh = _token(page)
    assert fresh != token
    created = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Copy two", "create_token": fresh},
        follow_redirects=False)
    assert created.status_code == 302
    assert len(_dataset_ids(authed)) == 3


def test_clone_replay_after_clone_deleted_is_gone(authed):
    source_id = _make_dataset(authed)
    token = _token(authed.get(
        f"/datasets/{source_id}").get_data(as_text=True))
    form = {"new_name": "", "create_token": token}
    first = authed.post(f"/datasets/{source_id}/clone",
                        data=form, follow_redirects=False)
    clone_id = first.location.rstrip("/").split("/")[-1]
    authed.post(f"/datasets/{clone_id}/delete",
                follow_redirects=True)
    replay = authed.post(f"/datasets/{source_id}/clone",
                         data=form)
    assert replay.status_code == 409
    page = replay.get_data(as_text=True)
    assert "has since been deleted" in page
    assert "nothing was restored" in page
    assert _dataset_ids(authed) == [source_id]
    created = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "", "create_token": _token(page)},
        follow_redirects=False)
    assert created.status_code == 302
    assert len(_dataset_ids(authed)) == 2


def test_clone_replay_survives_source_delete(authed):
    source_id = _make_dataset(authed)
    token = _token(authed.get(
        f"/datasets/{source_id}").get_data(as_text=True))
    form = {"new_name": "", "create_token": token}
    first = authed.post(f"/datasets/{source_id}/clone",
                        data=form, follow_redirects=False)
    assert first.status_code == 302
    authed.post(f"/datasets/{source_id}/delete",
                follow_redirects=True)
    replay = authed.post(f"/datasets/{source_id}/clone",
                         data=form, follow_redirects=False)
    assert replay.status_code == 302
    assert replay.location.split("?")[0] == \
        first.location.split("?")[0]
    assert "notice=already-cloned" in replay.location
    assert len(_dataset_ids(authed)) == 1


def test_clone_unsigned_token_never_binds(authed):
    source_id = _make_dataset(authed)
    for _ in range(2):
        resp = authed.post(
            f"/datasets/{source_id}/clone",
            data={"new_name": "", "create_token": "planted.token"},
            follow_redirects=False)
        assert resp.status_code == 302
        assert "notice=already" not in resp.location
    assert len(_dataset_ids(authed)) == 3


def test_token_from_one_form_never_replays_as_another(authed):
    # A builder token claimed by a builder create cannot
    # replay through the import form, and the reverse.
    builder_token = _token(
        authed.get("/datasets/new").get_data(as_text=True))
    form = {
        "dataset_name": "orders",
        "col_name": ["order_id"], "col_type": ["integer"],
        "col_required": ["yes"], "col_unique": ["yes"],
        "col_min": [""], "col_max": [""],
        "col_pattern": [""], "col_allowed": [""],
        "create_token": builder_token,
    }
    created = authed.post("/datasets/new", data=form,
                          follow_redirects=False)
    assert created.status_code == 302
    cross = _import(authed, builder_token)
    assert cross.status_code == 409
    assert len(_dataset_ids(authed)) == 1


def test_replay_notice_takes_focus(authed):
    dataset_id = _make_dataset(authed)
    page = authed.get(
        f"/datasets/{dataset_id}?notice=already-cloned"
    ).get_data(as_text=True)
    assert 'id="page-notice"' in page
    assert 'tabindex="-1"' in page
    assert "data-notice-focus" in page
    app_js = (ROOT / "static" / "app.js").read_text()
    assert "data-notice-focus" in app_js
    assert "notice.focus()" in app_js
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert "clone-double-submit-replay" in driver
    assert "replay-notice-focus" in driver


def test_clone_missing_source_still_404(authed):
    resp = authed.post("/datasets/99999/clone",
                       data={"new_name": ""})
    assert resp.status_code == 404


def test_expired_claim_is_conflict_never_silent_create(
        authed, tmp_path):
    import sqlite3
    from datetime import datetime, timedelta, timezone

    token = _token(authed.get("/").get_data(as_text=True))
    assert _import(authed, token).status_code == 302
    db = sqlite3.connect(tmp_path / "test.db")
    old = (datetime.now(timezone.utc)
           - timedelta(days=8)).isoformat()
    db.execute(
        "UPDATE builder_create_tokens SET created_at = ?", (old,))
    db.commit()
    db.close()
    retry = _import(authed, token)
    assert retry.status_code == 409
    assert "seven days" in retry.get_data(as_text=True)
    assert len(_dataset_ids(authed)) == 1


def test_unclaimed_token_expires_after_seven_days():
    import hashlib
    import hmac
    import time

    import store

    secret = "test-secret"
    issued = int(time.time()) - 8 * 24 * 3600
    raw = "x" * 32
    sig = hmac.new(
        secret.encode(), f"7:{issued}:{raw}".encode(),
        hashlib.sha256).hexdigest()[:32]
    assert store.valid_create_token(
        secret, 7, f"{issued}.{raw}.{sig}") == ""
    fresh = store.issue_create_token(secret, 7)
    assert store.valid_create_token(secret, 7, fresh) == fresh
    assert store.valid_create_token(secret, 8, fresh) == ""


def test_clone_deleted_source_edited_name_is_conflict(authed):
    source_id = _make_dataset(authed)
    token = _token(authed.get(
        f"/datasets/{source_id}").get_data(as_text=True))
    first = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Copy one", "create_token": token},
        follow_redirects=False)
    assert first.status_code == 302
    authed.post(f"/datasets/{source_id}/delete",
                follow_redirects=True)
    retry = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Copy two", "create_token": token})
    assert retry.status_code == 409
    assert len(_dataset_ids(authed)) == 1


def test_import_key_reorder_replays(authed):
    token = _token(authed.get("/").get_data(as_text=True))
    assert _import(authed, token).status_code == 302
    reordered = {
        "columns": [
            {"unique": True, "required": True,
             "type": "integer", "name": "order_id"},
            {"required": True, "type": "number",
             "name": "amount"},
        ],
        "name": "Weekly orders",
    }
    second = _import(authed, token, reordered)
    assert second.status_code == 302
    assert "notice=already-imported" in second.location
    assert len(_dataset_ids(authed)) == 1


def test_clone_name_whitespace_replays(authed):
    source_id = _make_dataset(authed)
    token = _token(authed.get(
        f"/datasets/{source_id}").get_data(as_text=True))
    first = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Copy one", "create_token": token},
        follow_redirects=False)
    assert first.status_code == 302
    second = authed.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "  Copy one  ",
              "create_token": token},
        follow_redirects=False)
    assert second.status_code == 302
    assert "notice=already-cloned" in second.location
    assert len(_dataset_ids(authed)) == 2


def test_concurrent_clone_double_submit_one_copy(tmp_path):
    import threading

    import store

    db_path = str(tmp_path / "race.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "racer", "hash")
    source_id = store.create_dataset(
        db_path, user_id, "Weekly orders", CONTRACT)
    token = store.issue_create_token("secret", user_id)
    results = []

    def clone():
        results.append(store.clone_dataset_once(
            db_path, source_id, user_id, "Copy", token))

    threads = [threading.Thread(target=clone) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(state for _id, state in results) == \
        ["created", "replay"]
    assert len({dataset_id for dataset_id, _s in results}) == 1
