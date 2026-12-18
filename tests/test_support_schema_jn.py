"""Track JN pins: support schema lives in its own module, unchanged.

The support table schema and migrations (_connect) moved verbatim
from support_routes.py into support_schema.py. These pins prove
identity across the leaf and its re-exporters, leaf isolation,
the schema round trip, and the route map total staying 110.
"""

import subprocess
import sys

import pilot
import support_routes
import support_schema
from app import create_app


def test_identity_across_leaf_and_reexporters():
    assert support_routes._connect is support_schema._connect
    assert pilot._connect is support_schema._connect
    assert support_routes._canonical_connect is (
        support_schema._canonical_connect)


def test_leaf_imports_without_support_routes():
    code = (
        "import sys; import support_schema; "
        "assert 'support_routes' not in sys.modules; "
        "assert 'pilot' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_schema_round_trip_and_idempotence(tmp_path):
    db = str(tmp_path / "jn.db")
    with support_schema._connect(db) as conn:
        tables = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {
            "support_messages", "support_replies", "support_notes",
            "support_events", "support_drafts",
            "support_source_fallback_counter",
            "beta_acceptances", "beta_acceptance_required",
        } <= tables
        conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (1, 'Hi', 'Body', '2026-12-17T00:00:00')")
        conn.commit()
    # Second connect runs migrations again without error or loss.
    with support_routes._connect(db) as conn:
        row = conn.execute(
            "SELECT subject, body FROM support_messages").fetchone()
        assert tuple(row) == ("Hi", "Body")


def test_route_map_total_unchanged(tmp_path):
    app = create_app(str(tmp_path / "jn-app.db"))
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    endpoints = {rule.endpoint for rule in rules}
    assert "pilot.support" in endpoints
    assert "pilot.admin_support" in endpoints
