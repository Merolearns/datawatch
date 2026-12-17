"""Track GG: share links extracted from recurring.

recurring re-exports every moved name identically, the shared
helpers live in recurring_helpers, and the share views stay
registered on the recurring blueprint with the same endpoint
names, URLs, and methods. Neither leaf imports recurring.
"""

import subprocess
import sys

from app import create_app
import recurring
import recurring_helpers
import share_links

HELPERS = (
    "KeyRateLimiter", "_CSV_IGNORABLE", "_csv_safe", "_db",
    "_invalid_attempt", "_login_required", "_no_store", "_now",
    "_owned_dataset", "_owned_run",
)
SHARE = (
    "SHARE_EXPIRY_DAYS", "SHARE_VIOLATION_LIMIT", "_csv_download",
    "_public", "_share_origin", "_shared_run", "_unavailable",
    "create_share", "revoke_share", "share_download",
    "share_page", "split_rows",
)


def test_moved_names_reexport_identically():
    for name in HELPERS:
        assert getattr(recurring, name) is getattr(
            recurring_helpers, name), name
    for name in SHARE:
        assert getattr(recurring, name) is getattr(
            share_links, name), name
    assert share_links.SHARE_EXPIRY_DAYS == (1, 7, 30, 90)
    assert share_links.SHARE_VIOLATION_LIMIT == 200


def test_leaves_import_without_recurring():
    code = (
        "import sys, recurring_helpers, share_links; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_share_routes_registered_unchanged(tmp_path):
    app = create_app(db_path=str(tmp_path / "gg.db"))
    rules = {
        rule.endpoint: rule
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("recurring.")
    }
    expected = {
        "recurring.create_share":
            ("/runs/<int:run_id>/share", {"POST"}),
        "recurring.revoke_share":
            ("/runs/<int:run_id>/share/<int:link_id>/revoke",
             {"POST"}),
        "recurring.share_page": ("/share/<token>", {"GET"}),
        "recurring.share_download":
            ("/share/<token>/<kind>.csv", {"GET"}),
    }
    for endpoint, (path, methods) in expected.items():
        rule = rules[endpoint]
        assert rule.rule == path, endpoint
        assert methods <= rule.methods, endpoint
    assert len(list(app.url_map.iter_rules())) == 110


def test_split_rows_and_csv_safe_round_trip(tmp_path):
    app = create_app(db_path=str(tmp_path / "gg.db"))
    client = app.test_client()
    header, clean, bad = recurring.split_rows(
        "id,name\n1,alpha\n2,beta\n3,gamma\n", {2})
    assert header == ["id", "name"]
    assert clean == [["1", "alpha"], ["3", "gamma"]]
    assert bad == [["2", "beta"]]
    assert recurring._csv_safe("=2+2") == "'=2+2"
    assert recurring._csv_safe("ordinary") == "ordinary"
    resp = client.get("/share/not-a-real-token")
    assert resp.status_code == 404
    assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"
