"""Track HF pins: recurring settings and fetch-now extracted from
recurring.py into recurring_settings.py."""

import re
import subprocess
import sys

import recurring
import recurring_settings
from app import create_app

MOVED = [
    "_TIME_RE",
    "_check_public_url",
    "_dataset_page_with_error",
    "_source_header",
    "fetch_now",
    "fetch_now_limiter",
    "recurring_settings",
]


def test_moved_names_identity():
    for name in MOVED:
        assert getattr(recurring, name) is getattr(
            recurring_settings, name), name
    assert recurring_settings.fetch_now_limiter.limit == 30
    assert recurring_settings.fetch_now_limiter.window == 3600


def test_leaf_import_without_recurring():
    code = (
        "import sys; import recurring_settings; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_settings_fetch_routes_and_total(tmp_path):
    app = create_app(str(tmp_path / "hf.db"))
    rules = {
        (r.rule, r.endpoint, tuple(sorted(r.methods - {"HEAD", "OPTIONS"})))
        for r in app.url_map.iter_rules()
    }
    assert (
        "/datasets/<int:dataset_id>/recurring-settings",
        "recurring.recurring_settings", ("POST",)) in rules
    assert (
        "/datasets/<int:dataset_id>/fetch-now",
        "recurring.fetch_now", ("POST",)) in rules
    assert len(list(app.url_map.iter_rules())) == 110
    assert app.view_functions["recurring.recurring_settings"] is (
        recurring_settings.recurring_settings)
    assert app.view_functions["recurring.fetch_now"] is (
        recurring_settings.fetch_now)


def test_helpers_and_signed_out_refusal(tmp_path):
    assert recurring_settings._TIME_RE.match("23:59")
    assert not recurring_settings._TIME_RE.match("24:00")
    assert recurring_settings._source_header({}) is None
    client = create_app(str(tmp_path / "hf.db")).test_client()
    landing = client.get("/").get_data(as_text=True)
    token = re.search(
        r'name="csrf_token"[^>]*value="([^"]+)"', landing).group(1)
    for path in ("/datasets/1/recurring-settings",
                 "/datasets/1/fetch-now"):
        resp = client.post(path, data={"csrf_token": token})
        assert resp.status_code == 302, path
