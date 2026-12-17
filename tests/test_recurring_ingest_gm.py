"""Track GM: account page, API keys, and ingest API extracted.

recurring re-exports every moved name identically and registers
the views on its blueprints in the original position, so endpoint
names, URLs, and methods are unchanged. The leaf never imports
recurring and is canonical for patching the ingest limiters and
MAX_INGEST_BYTES.
"""

import subprocess
import sys

from app import create_app
import ingest_account
import recurring

MOVED = (
    "MAX_ACTIVE_KEYS", "MAX_INGEST_BYTES", "API_VIOLATION_LIMIT",
    "render_account_page", "_account_page", "account",
    "create_api_key", "revoke_api_key", "ingest_limiter",
    "account_ingest_limiter", "_ingest_slots", "_ingest_in_flight",
    "_ingest_lock", "_json_error", "_api_too_large",
    "_api_key_from_request", "_safe_filename", "ingest",
    "_read_ingest", "_admit_ingest", "_validate_ingest",
    "_ingest_response",
)


def test_moved_names_reexport_identically():
    for name in MOVED:
        assert getattr(recurring, name) is getattr(
            ingest_account, name), name
    assert ingest_account.MAX_ACTIVE_KEYS == 10
    assert ingest_account.MAX_INGEST_BYTES == 5 * 1024 * 1024
    assert ingest_account.API_VIOLATION_LIMIT == 100


def test_leaf_imports_without_recurring():
    code = (
        "import sys, ingest_account; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_account_and_ingest_routes_registered_unchanged(tmp_path):
    app = create_app(db_path=str(tmp_path / "gm.db"))
    rules = {
        rule.endpoint: rule
        for rule in app.url_map.iter_rules()
    }
    expected = {
        "recurring.account": ("/account", {"GET"}),
        "recurring.create_api_key":
            ("/account/api-keys", {"POST"}),
        "recurring.revoke_api_key":
            ("/account/api-keys/<int:key_id>/revoke", {"POST"}),
        "recurring_api.ingest":
            ("/api/datasets/<int:dataset_id>/ingest", {"POST"}),
    }
    for endpoint, (path, methods) in expected.items():
        rule = rules[endpoint]
        assert rule.rule == path, endpoint
        assert methods <= rule.methods, endpoint
    assert len(list(app.url_map.iter_rules())) == 110


def test_safe_filename_and_signed_out_refusals(tmp_path):
    app = create_app(db_path=str(tmp_path / "gm.db"))
    client = app.test_client()
    assert recurring._safe_filename("../../etc/passwd") == "passwd"
    assert recurring._safe_filename("") == "api-upload.csv"
    assert recurring._safe_filename("a b.csv") == "a b.csv"
    resp = client.get("/account")
    assert resp.status_code == 302
    resp = client.post("/api/datasets/1/ingest", data="id\n1\n")
    assert resp.status_code == 401
    assert resp.get_json() == {"error": "Missing API key."}
