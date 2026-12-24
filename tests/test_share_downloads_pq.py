"""Track PQ pins: the share CSV download machinery lives in
share_downloads, re-exported identically through share_links
and recurring, with the download behavior unchanged.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import auth
import monitor
import recurring
import share_downloads
import share_links
import store
from app import create_app

MOVED = ("_csv_download", "split_rows", "share_download")

CONTRACT = {
    "name": "PQ pin dataset",
    "columns": [
        {
            "name": "item",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "qty",
            "type": "number",
            "required": True,
            "unique": False,
            "min": 0,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
    ],
}

CSV_TEXT = "item,qty\napple,3\nbanana,-2\ncherry,5\n"


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(share_links, name) is getattr(share_downloads, name)
        assert getattr(recurring, name) is getattr(share_downloads, name)


def test_moved_names_live_in_the_leaf():
    for name in MOVED:
        assert getattr(share_downloads, name).__module__ == "share_downloads"


def test_leaf_binds_the_canonical_helper_objects():
    import recurring_helpers
    import share_access

    for name in ("_public", "_shared_run", "_unavailable"):
        assert getattr(share_downloads, name) is getattr(share_access, name)
        assert getattr(share_links, name) is getattr(share_access, name)
    for name in ("_csv_safe", "_db"):
        assert getattr(share_downloads, name) is getattr(
            recurring_helpers, name)
    assert share_links._db is recurring_helpers._db


def test_leaf_does_not_import_share_links():
    code = (
        "import sys\n"
        "import share_downloads\n"
        "assert 'share_links' not in sys.modules\n"
        "assert 'recurring' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_round_trips():
    for name in MOVED:
        func = getattr(share_downloads, name)
        blob = pickle.dumps(func)
        assert b"share_downloads" in blob
        assert pickle.loads(blob) is func


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        blob = ("cshare_links\n" + name + "\n.").encode()
        assert pickle.loads(blob) is getattr(share_downloads, name)


def test_split_rows_round_trip():
    header, clean, bad = share_downloads.split_rows(CSV_TEXT, {2})
    assert header == ["item", "qty"]
    assert clean == [["apple", "3"], ["cherry", "5"]]
    assert bad == [["banana", "-2"]]


def test_split_rows_skips_blank_lines_like_the_parser():
    header, clean, bad = share_downloads.split_rows(
        "item,qty\n\napple,3\n\n", set())
    assert header == ["item", "qty"]
    assert clean == [["apple", "3"]]
    assert bad == []


def test_csv_download_quotes_and_neutralizes_formulas(tmp_path):
    app = create_app(str(tmp_path / "pq.db"))
    with app.test_request_context():
        resp = share_downloads._csv_download(
            [["item", "note"], ["apple", "=2+2"]], "out.csv")
    body = resp.get_data(as_text=True)
    assert '"item","note"' in body
    assert "'=2+2" in body
    assert resp.headers["Content-Disposition"] == (
        'attachment; filename="out.csv"')
    assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert resp.headers["Cache-Control"] == "no-store"


def _seeded_app(tmp_path):
    db_path = str(tmp_path / "pq.db")
    app = create_app(db_path)
    store.init_db(db_path)
    user_id = store.create_user(
        db_path, "pq_user", auth.hash_password("pq-password-1"))
    dataset_id = store.create_dataset(
        db_path, user_id, "PQ pin dataset", CONTRACT)
    dataset = store.get_dataset(db_path, dataset_id)
    run_id, _result = monitor.execute_run(
        db_path, dataset, CSV_TEXT, "pq.csv")
    return app, db_path, run_id


def test_share_download_route_registered_on_the_leaf_view(tmp_path):
    app, _db_path, _run_id = _seeded_app(tmp_path)
    rules = {
        rule.endpoint: rule
        for rule in app.url_map.iter_rules()
        if rule.endpoint == "recurring.share_download"
    }
    assert set(rules) == {"recurring.share_download"}
    rule = rules["recurring.share_download"]
    assert rule.rule == "/share/<token>/<kind>.csv"
    assert app.view_functions["recurring.share_download"] is (
        share_downloads.share_download)


def test_share_downloads_http_round_trip(tmp_path):
    app, db_path, run_id = _seeded_app(tmp_path)
    token = "pq-pin-token"
    expires = "2999-01-01T00:00:00+00:00"
    store.create_share_link(db_path, run_id, token, expires)
    client = app.test_client()

    clean = client.get(f"/share/{token}/clean.csv")
    assert clean.status_code == 200
    assert clean.headers["Content-Disposition"] == (
        f'attachment; filename="run-{run_id}-clean-rows.csv"')
    assert '"apple","3"' in clean.get_data(as_text=True)
    assert "banana" not in clean.get_data(as_text=True)

    bad = client.get(f"/share/{token}/bad.csv")
    assert bad.status_code == 200
    assert '"banana"' in bad.get_data(as_text=True)
    # The -2 cell is formula-neutralized on the way out, as before.
    assert "\"'-2\"" in bad.get_data(as_text=True)

    violations = client.get(f"/share/{token}/violations.csv")
    assert violations.status_code == 200
    vbody = violations.get_data(as_text=True)
    assert '"row","column","rule","severity","value","acknowledged"' in vbody
    assert '"2","qty","range","error"' in vbody


def test_share_download_unknown_kind_and_token_unavailable(tmp_path):
    app, db_path, run_id = _seeded_app(tmp_path)
    token = "pq-pin-token-2"
    store.create_share_link(
        db_path, run_id, token, "2999-01-01T00:00:00+00:00")
    client = app.test_client()
    assert client.get(f"/share/{token}/other.csv").status_code == 404
    assert client.get("/share/no-such-token/clean.csv").status_code == 404
