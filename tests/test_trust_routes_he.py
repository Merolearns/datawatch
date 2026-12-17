"""Track HE pins: account/legal routes extracted from trust.py into
trust_account_routes.py."""

import subprocess
import sys

import trust
import trust_account_routes
from app import create_app


def test_register_identity():
    assert trust.register_account_routes is trust_account_routes.register


def test_leaf_import_without_trust():
    code = (
        "import sys; import trust_account_routes; "
        "assert 'trust' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_account_legal_routes_and_total(tmp_path):
    app = create_app(str(tmp_path / 'he.db'))
    rules = {(r.rule, r.endpoint) for r in app.url_map.iter_rules()}
    for rule, endpoint in [
        ("/account/password", "account_password"),
        ("/account/guard-notice/dismiss", "guard_notice_dismiss"),
        ("/account/export", "account_export"),
        ("/account/delete", "account_delete"),
        ("/account/email", "account_email"),
        ("/account/email/resend-verification", "account_email_resend"),
        ("/verify-email/<token>", "verify_email"),
        ("/password-reset", "password_reset_request"),
        ("/password-reset/<token>", "password_reset_confirm"),
        ("/privacy", "privacy"),
        ("/terms", "terms"),
    ]:
        assert (rule, endpoint) in rules
    assert len(list(app.url_map.iter_rules())) == 110


def test_legal_pages_and_signed_out_refusal(tmp_path):
    client = create_app(str(tmp_path / 'he.db')).test_client()
    assert client.get("/privacy").status_code == 200
    assert client.get("/terms").status_code == 200
    assert client.get("/account/export").status_code == 302
