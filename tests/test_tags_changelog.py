"""Track M: dataset tags and the public changelog."""

import datetime
import json

import pytest

import changelog
import store
from app import create_app

CONTRACT = {
    "name": "Weekly orders",
    "columns": [
        {
            "name": "order_id",
            "type": "integer",
            "required": True,
            "unique": True,
            "min": 1,
            "max": None,
            "pattern": None,
            "allowed": None,
        }
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "tags.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(db)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "tag-user", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
    )
    return client


def uid(db, username="tag-user"):
    return store.get_user(db, username)["id"]


def make_dataset(db, name="Acme orders", username="tag-user"):
    return store.create_dataset(db, uid(db, username), name, CONTRACT)


# --- Normalization ---


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Acme Corp", "acme-corp"),
        ("  Q1_2026 ", "q1-2026"),
        ("a--b", "a-b"),
        ("-x-", "x"),
        ("bookkeeping", "bookkeeping"),
        ("tag1", "tag1"),
    ],
)
def test_normalize_tag_valid(raw, expected):
    assert store.normalize_tag(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "café", "a/b", "a.b", "a,b", "x" * 33, "---", None, 42],
)
def test_normalize_tag_invalid(raw):
    assert store.normalize_tag(raw) is None


# --- Store CRUD ---


def test_add_list_remove_tags(db, authed):
    dataset_id = make_dataset(db)
    tags, error = store.add_dataset_tags(
        db, dataset_id, uid(db), ["Acme Corp", "bookkeeping", "acme-corp"]
    )
    assert error is None
    assert tags == ["acme-corp", "bookkeeping"]
    assert store.list_dataset_tags(db, dataset_id) == tags
    # Re-adding an existing tag is a no-op, not an error.
    tags, error = store.add_dataset_tags(db, dataset_id, uid(db), ["ACME CORP"])
    assert error is None and tags == ["acme-corp", "bookkeeping"]
    assert store.remove_dataset_tag(db, dataset_id, uid(db), "Bookkeeping")
    assert store.list_dataset_tags(db, dataset_id) == ["acme-corp"]
    assert not store.remove_dataset_tag(db, dataset_id, uid(db), "bookkeeping")


def test_add_tags_atomic_on_invalid(db, authed):
    dataset_id = make_dataset(db)
    tags, error = store.add_dataset_tags(
        db, dataset_id, uid(db), ["good-tag", "bad/tag"]
    )
    assert tags is None and error
    assert store.list_dataset_tags(db, dataset_id) == []


def test_add_tags_limit(db, authed):
    dataset_id = make_dataset(db)
    ten = [f"tag-{i}" for i in range(store.MAX_TAGS_PER_DATASET)]
    tags, error = store.add_dataset_tags(db, dataset_id, uid(db), ten)
    assert error is None and len(tags) == store.MAX_TAGS_PER_DATASET
    tags, error = store.add_dataset_tags(db, dataset_id, uid(db), ["one-more"])
    assert tags is None and "at most" in error
    assert len(store.list_dataset_tags(db, dataset_id)) == (
        store.MAX_TAGS_PER_DATASET
    )


def test_tags_owner_only(db, authed, client):
    dataset_id = make_dataset(db)
    client.post(
        "/register",
        data={"username": "other-user", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
    )
    other = uid(db, "other-user")
    assert store.add_dataset_tags(db, dataset_id, other, ["x"]) == (None, None)
    store.add_dataset_tags(db, dataset_id, uid(db), ["mine"])
    assert not store.remove_dataset_tag(db, dataset_id, other, "mine")
    assert store.list_dataset_tags(db, dataset_id) == ["mine"]


def test_sample_dataset_cannot_be_tagged(db, authed):
    resp = authed.post("/datasets/sample")
    assert resp.status_code in (200, 302)
    rows = store.dataset_health(db, uid(db))
    sample = next(row for row in rows if row["is_sample"])
    tags, error = store.add_dataset_tags(db, sample["id"], uid(db), ["x"])
    assert tags is None and "sample" in error
    page = authed.get(f"/datasets/{sample['id']}").get_data(as_text=True)
    assert 'id="tags"' not in page
    resp = authed.post(f"/datasets/{sample['id']}/tags", data={"tags": "x"})
    assert resp.status_code == 400


def test_tags_deleted_with_dataset_and_account(db, authed):
    dataset_id = make_dataset(db)
    store.add_dataset_tags(db, dataset_id, uid(db), ["gone-soon"])
    assert store.delete_dataset(db, dataset_id, uid(db))
    assert store.list_dataset_tags(db, dataset_id) == []

    dataset_id = make_dataset(db, name="Second")
    store.add_dataset_tags(db, dataset_id, uid(db), ["also-gone"])
    assert store.delete_account(db, uid(db))
    assert store.list_dataset_tags(db, dataset_id) == []


def test_tags_in_account_export(db, authed):
    dataset_id = make_dataset(db)
    store.add_dataset_tags(db, dataset_id, uid(db), ["acme", "q1"])
    export = store.export_account(db, uid(db))
    exported = next(d for d in export["datasets"] if d["id"] == dataset_id)
    assert exported["tags"] == ["acme", "q1"]
    page = authed.get("/account/export").get_data(as_text=True)
    assert json.loads(page)["datasets"][0]["tags"] == ["acme", "q1"]


# --- Dashboard and dataset page ---


def test_tag_routes_and_pages(db, authed):
    dataset_id = make_dataset(db)
    resp = authed.post(
        f"/datasets/{dataset_id}/tags", data={"tags": "Acme Corp, bookkeeping"}
    )
    assert resp.status_code == 302
    assert store.list_dataset_tags(db, dataset_id) == [
        "acme-corp",
        "bookkeeping",
    ]
    page = authed.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert 'id="tags"' in page and "acme-corp" in page
    dashboard = authed.get("/").get_data(as_text=True)
    assert 'href="/?tag=acme-corp"' in dashboard
    assert 'name="tag"' in dashboard
    resp = authed.post(
        f"/datasets/{dataset_id}/tags/remove", data={"tag": "acme-corp"}
    )
    assert resp.status_code == 302
    assert store.list_dataset_tags(db, dataset_id) == ["bookkeeping"]


def test_tag_route_errors(db, authed):
    dataset_id = make_dataset(db)
    resp = authed.post(f"/datasets/{dataset_id}/tags", data={"tags": "bad/tag"})
    assert resp.status_code == 400
    assert store.list_dataset_tags(db, dataset_id) == []
    resp = authed.post("/datasets/999999/tags", data={"tags": "x"})
    assert resp.status_code == 404


def test_dashboard_tag_filter_combined(db, authed):
    acme = make_dataset(db, name="Acme orders")
    beta = make_dataset(db, name="Beta orders")
    gamma = make_dataset(db, name="Gamma invoices")
    store.add_dataset_tags(db, acme, uid(db), ["client-a", "weekly"])
    store.add_dataset_tags(db, beta, uid(db), ["weekly"])
    store.add_dataset_tags(db, gamma, uid(db), ["client-a"])

    def listed(page, dataset_id):
        return f'href="/datasets/{dataset_id}"' in page

    page = authed.get("/?tag=client-a").get_data(as_text=True)
    assert listed(page, acme) and listed(page, gamma)
    assert not listed(page, beta)
    assert "Showing 2 of 3" in page

    # Tag combined with name search.
    page = authed.get("/?tag=client-a&q=gamma").get_data(as_text=True)
    assert listed(page, gamma) and not listed(page, acme)

    # Tag combined with status: all three are No data yet.
    page = authed.get("/?tag=weekly&status=no-data").get_data(as_text=True)
    assert listed(page, acme) and listed(page, beta)
    assert not listed(page, gamma)
    page = authed.get("/?tag=weekly&status=healthy").get_data(as_text=True)
    assert "No datasets match" in page

    # Unknown and unnormalizable tags match nothing, never everything.
    for query in ("/?tag=nope", "/?tag=bad%2Ftag"):
        page = authed.get(query).get_data(as_text=True)
        assert "No datasets match" in page
        assert not listed(page, acme)


def test_health_rows_carry_tags(db, authed):
    dataset_id = make_dataset(db)
    store.add_dataset_tags(db, dataset_id, uid(db), ["b-tag", "a-tag"])
    rows = store.dataset_health(db, uid(db))
    row = next(r for r in rows if r["id"] == dataset_id)
    assert row["tags"] == ["a-tag", "b-tag"]


# --- Changelog ---


def test_changelog_entries_dated_and_ordered():
    dates = []
    for entry in changelog.ENTRIES:
        parsed = datetime.date.fromisoformat(entry["date"])
        dates.append(parsed)
        assert entry["title"].strip()
        assert entry["items"]
        for item in entry["items"]:
            assert item.strip()
            assert "—" not in item  # no em dashes in new prose
    assert dates == sorted(dates, reverse=True)
    assert len(set(dates)) == len(dates)


def test_changelog_page_and_sitemap(client):
    resp = client.get("/changelog")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "Changelog" in page and "beta" in page
    assert 'rel="canonical"' in page and "/changelog" in page
    for entry in changelog.ENTRIES:
        assert entry["date"] in page
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/changelog" in sitemap
    landing = client.get("/").get_data(as_text=True)
    assert 'href="/changelog"' in landing


def test_changelog_no_invented_metrics(client):
    page = client.get("/changelog").get_data(as_text=True).casefold()
    for claim in ("customers", "revenue", "mrr", "users strong", "5-star"):
        assert claim not in page


def test_max_length_tags_survive_health_query(db, authed):
    dataset_id = make_dataset(db)
    longest = [f"t{i}" + "x" * 30 for i in range(store.MAX_TAGS_PER_DATASET)]
    assert all(len(tag) == store.MAX_TAG_LENGTH for tag in longest)
    tags, error = store.add_dataset_tags(db, dataset_id, uid(db), longest)
    assert error is None
    rows = store.dataset_health(db, uid(db))
    row = next(r for r in rows if r["id"] == dataset_id)
    assert row["tags"] == sorted(longest)


def test_normalize_tag_idempotent():
    for raw in ["Acme Corp", "Q1_2026", "a--b", "bookkeeping"]:
        once = store.normalize_tag(raw)
        assert store.normalize_tag(once) == once
