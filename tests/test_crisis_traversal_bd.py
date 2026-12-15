"""Track BD: crisis-state traversal and builder idempotency.

The builder create form carries a one-time token: a double
submit, or a retry after the success response was lost, lands
on the dataset the first submit created instead of making a
second copy. Crisis states (expired form, lockout, draft
banner) get forward/reverse traversal bounds in the harness.
"""

import importlib.util
import re
from pathlib import Path

import pytest

from app import create_app

FORM = {
    "dataset_name": "orders",
    "col_name": ["order_id", "amount"],
    "col_type": ["integer", "number"],
    "col_required": ["yes", "yes"],
    "col_unique": ["yes", "no"],
    "col_min": ["", "0"],
    "col_max": ["", ""],
    "col_pattern": ["", ""],
    "col_allowed": ["", ""],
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


def _token_from_builder(client):
    page = client.get("/datasets/new").get_data(as_text=True)
    match = re.search(
        r'name="create_token" value="([^"]+)"', page)
    assert match, "builder form carries no create token"
    return match.group(1)


def _dataset_ids(client):
    page = client.get("/").get_data(as_text=True)
    return sorted(set(re.findall(r'href="/datasets/(\d+)"', page)))


def test_double_submit_creates_one_dataset(authed):
    token = _token_from_builder(authed)
    form = dict(FORM, create_token=token)
    first = authed.post("/datasets/new", data=form,
                        follow_redirects=False)
    assert first.status_code == 302
    second = authed.post("/datasets/new", data=form,
                         follow_redirects=False)
    assert second.status_code == 302
    assert second.location.split("?")[0] == \
        first.location.split("?")[0]
    assert "notice=already-created" in second.location
    assert len(_dataset_ids(authed)) == 1
    page = authed.get(second.location).get_data(as_text=True)
    assert "Already saved" in page
    assert "no duplicate" in page
    assert "were not applied" in page


def test_edited_retry_is_conflict_not_silent_loss(authed):
    token = _token_from_builder(authed)
    first = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=token),
        follow_redirects=False)
    assert first.status_code == 302
    # Edited retry: nothing created or changed, edited values
    # shown back with a fresh token for an explicit create.
    retry = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=token,
                  dataset_name="renamed-retry"))
    assert retry.status_code == 409
    page = retry.get_data(as_text=True)
    assert "already submitted" in page
    assert "were not saved" in page
    assert "renamed-retry" in page
    assert len(_dataset_ids(authed)) == 1
    fresh = re.search(
        r'name="create_token" value="([^"]+)"', page).group(1)
    assert fresh != token
    created = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=fresh,
                  dataset_name="renamed-retry"),
        follow_redirects=False)
    assert created.status_code == 302
    assert len(_dataset_ids(authed)) == 2


def test_unsigned_token_never_binds(authed):
    # A planted or invented token is ignored, so it cannot
    # force later submissions back to the first dataset.
    for _ in range(2):
        resp = authed.post(
            "/datasets/new",
            data=dict(FORM, create_token="planted-token-value"),
            follow_redirects=False)
        assert resp.status_code == 302
        assert "already-created" not in resp.location
    assert len(_dataset_ids(authed)) == 2


def test_fresh_token_creates_second_dataset(authed):
    for _ in range(2):
        token = _token_from_builder(authed)
        resp = authed.post(
            "/datasets/new",
            data=dict(FORM, create_token=token),
            follow_redirects=False)
        assert resp.status_code == 302
        assert "already-created" not in resp.location
    assert len(_dataset_ids(authed)) == 2


def test_no_token_still_creates(authed):
    resp = authed.post("/datasets/new", data=FORM,
                       follow_redirects=False)
    assert resp.status_code == 302
    assert len(_dataset_ids(authed)) == 1


def test_error_rerender_keeps_same_token(authed):
    token = _token_from_builder(authed)
    bad = dict(FORM, create_token=token,
               col_name=["order_id", "order_id"])
    resp = authed.post("/datasets/new", data=bad)
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    match = re.search(r'name="create_token" value="([^"]+)"', page)
    assert match and match.group(1) == token
    fixed = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=token),
        follow_redirects=False)
    assert fixed.status_code == 302
    assert len(_dataset_ids(authed)) == 1


def test_token_is_per_user(authed, client):
    token = _token_from_builder(authed)
    authed.post("/datasets/new",
                data=dict(FORM, create_token=token),
                follow_redirects=False)
    other = client
    other.post("/logout", follow_redirects=True)
    other.post(
        "/register",
        data={"username": "second", "password": "password123"},
        follow_redirects=True,
    )
    resp = other.post(
        "/datasets/new",
        data=dict(FORM, create_token=token),
        follow_redirects=False)
    assert resp.status_code == 302
    assert "already-created" not in resp.location
    assert len(_dataset_ids(other)) == 1


def test_replay_after_delete_never_auto_recreates(authed):
    token = _token_from_builder(authed)
    first = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=token),
        follow_redirects=False)
    dataset_id = first.location.rstrip("/").split("/")[-1]
    authed.post(f"/datasets/{dataset_id}/delete",
                follow_redirects=True)
    assert _dataset_ids(authed) == []
    replay = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=token))
    assert replay.status_code == 409
    page = replay.get_data(as_text=True)
    assert "has since been deleted" in page
    assert "nothing was restored" in page
    assert _dataset_ids(authed) == []
    fresh = re.search(
        r'name="create_token" value="([^"]+)"', page).group(1)
    created = authed.post(
        "/datasets/new",
        data=dict(FORM, create_token=fresh),
        follow_redirects=False)
    assert created.status_code == 302
    assert len(_dataset_ids(authed)) == 1


def _harness():
    path = Path(__file__).resolve().parent.parent / \
        "scripts" / "rendered_proof.py"
    spec = importlib.util.spec_from_file_location(
        "rendered_proof_bd", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REQUIRED = {
    "expired-form": ["a [Return to your datasets]"],
    "lockout": ["a [Forgot your password?]"],
    "draft-banner": ["button [Restore draft]",
                     "button [Discard draft]"],
    "beta-partial-error": [
        "button [Accept and continue]",
        "a [beta terms (version 2)]"],
}


def _crisis(name, stops, forward=(0, 1, 2, 3)):
    return {
        "name": name,
        "tabStops": stops,
        "elements": REQUIRED[name],
        "reverse": {
            "forward": list(forward),
            "backward": list(forward[-2::-1]),
        },
    }


def _recovery():
    return {"steps": [], "crisis": [
        _crisis("expired-form", 19),
        _crisis("lockout", 20),
        _crisis("draft-banner", 112),
        _crisis("beta-partial-error", 20),
    ]}


def test_crisis_clean_states_pass():
    assert _harness().crisis_defects(_recovery()) == []


def test_crisis_missing_state_fails():
    recovery = _recovery()
    recovery["crisis"] = recovery["crisis"][:2]
    defects = _harness().crisis_defects(recovery)
    assert any("draft-banner" in d and "did not run" in d
               for d in defects)
    assert _harness().crisis_defects(None)
    assert _harness().crisis_defects({})


def test_crisis_bound_and_reverse_failures():
    recovery = _recovery()
    recovery["crisis"][0]["tabStops"] = 99
    recovery["crisis"][1]["reverse"]["backward"] = [3, 2, 1]
    recovery["crisis"][2]["reverse"] = None
    defects = _harness().crisis_defects(recovery)
    assert any("expired-form" in d and "bound" in d
               for d in defects)
    assert any("lockout" in d and "does not reverse" in d
               for d in defects)
    assert any("draft-banner" in d and "did not run" in d
               for d in defects)
    recovery = _recovery()
    recovery["crisis"][0]["tabStops"] = 3
    recovery["crisis"][1]["elements"] = []
    defects = _harness().crisis_defects(recovery)
    assert any("expired-form" in d and "floor" in d
               for d in defects)
    assert any("lockout" in d and "required stop" in d
               for d in defects)


def test_driver_captures_crisis_states():
    driver = (Path(__file__).resolve().parent.parent /
              "scripts" / "rendered_proof_driver.js"
              ).read_text()
    for name in ("expired-form", "lockout", "draft-banner"):
        assert f'crisisAudit(sessionId, "{name}")' in driver
    # Track DT call wraps across lines.
    assert 'crisisAudit(\n      sessionId, ' \
        '"beta-partial-error")' in driver
    assert "return { steps, crisis }" in driver
