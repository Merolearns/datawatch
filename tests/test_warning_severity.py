"""Track X: per-column warning severity.

Warnings are reported and counted separately, never fail a delivery,
never put a row in the bad-rows export, weigh a quarter of an error
in the score, and alert only when the owner sets a threshold.
"""

import io
import json
import re

import pytest

import checker
import contract_diff
import digest
import engine
import violation_counts
import monitor
import store
from app import create_app

WARN_CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {
            "name": "channel",
            "type": "string",
            "allowed": ["web", "store"],
            "severity": "warning",
        },
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
DIRTY = "order_id,channel,amount\n1,partner,10\n2,web,-5\n3,store,7\n"
WARN_ONLY = "order_id,channel,amount\n1,partner,10\n2,web,5\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123", "accept_beta": "1", "accept_limits": "1"})
    return c


def make_dataset(db, contract=None, name="orders"):
    user = store.get_user(db, "owner")
    return store.create_dataset(db, user["id"], name, contract or WARN_CONTRACT)


def run_file(db, dataset_id, text=DIRTY):
    dataset = store.get_dataset(db, dataset_id)
    return monitor.execute_run(db, dataset, text, "orders.csv", source="manual")


# --- Engine severity matrix ---


def test_warning_column_violations_are_warnings():
    rows = engine.parse_csv_text(WARN_ONLY)
    result = engine.validate(rows, WARN_CONTRACT)
    assert result["summary"] == {"errors": 0, "warnings": 1}
    assert result["passed"] is True
    assert result["passed_with_warnings"] is True
    assert result["bad_rows"] == []
    assert result["warning_rows"] == [1]
    assert result["violations"][0]["severity"] == "warning"
    assert result["violations_summary"] == [
        {"column": "channel", "rule": "allowed", "severity": "warning", "count": 1}
    ]
    assert result["column_stats"]["channel"]["warnings"] == 1


def test_mixed_errors_and_warnings_split_rows():
    result = engine.validate(engine.parse_csv_text(DIRTY), WARN_CONTRACT)
    assert result["summary"] == {"errors": 1, "warnings": 1}
    assert result["passed"] is False
    assert result["passed_with_warnings"] is False
    assert result["bad_rows"] == [2]
    assert result["warning_rows"] == [1]


def test_every_rule_honors_column_severity():
    contract = {
        "name": "t",
        "columns": [
            {
                "name": "code",
                "type": "integer",
                "required": True,
                "unique": True,
                "min": 10,
                "max": 20,
                "pattern": "[0-9]+",
                "allowed": ["11", "12"],
                "severity": "warning",
            }
        ],
    }
    rows = [{"code": ""}, {"code": "x"}, {"code": "5"}, {"code": "5"}, {"code": "99"}]
    result = engine.validate(rows, contract)
    assert result["summary"]["errors"] == 0
    assert result["summary"]["warnings"] == result["violations_total"] > 0
    assert all(v["severity"] == "warning" for v in result["violations"])
    assert result["passed"] is True


def test_missing_warning_column_warns_missing_error_column_fails():
    rows = [{"order_id": "1", "amount": "5"}]
    result = engine.validate(rows, WARN_CONTRACT)
    assert result["summary"] == {"errors": 0, "warnings": 1}
    assert result["violations"][0]["rule"] == "missing_column"
    assert result["passed"] is True

    rows = [{"channel": "web", "amount": "5"}]
    result = engine.validate(rows, WARN_CONTRACT)
    assert result["summary"]["errors"] == 1
    assert result["passed"] is False


def test_alias_conflict_stays_error_on_warning_column():
    contract = {
        "name": "t",
        "columns": [
            {
                "name": "channel",
                "type": "string",
                "aliases": ["Channel"],
                "severity": "warning",
            }
        ],
    }
    result = engine.validate([{"channel": "web", "Channel": "store"}], contract)
    assert result["summary"] == {"errors": 1, "warnings": 0}
    assert result["violations"][0]["rule"] == "alias_conflict"


def test_default_severity_is_error_and_invalid_rejected():
    contract = {"name": "t", "columns": [{"name": "a", "type": "integer"}]}
    result = engine.validate([{"a": "x"}], contract)
    assert result["summary"] == {"errors": 1, "warnings": 0}
    bad = {
        "name": "t",
        "columns": [{"name": "a", "type": "string", "severity": "info"}],
    }
    with pytest.raises(ValueError, match="severity"):
        engine.validate_contract(bad)


# --- Scoring formula ---


def test_score_weights_warnings_at_a_quarter():
    rows = engine.parse_csv_text(WARN_ONLY)
    result = engine.validate(rows, WARN_CONTRACT)
    expected = round(
        100 * (1 - (0 + 0.25 * 1) / result["checks_run"]), 1
    )
    assert result["score"] == expected
    assert result["score"] < 100

    # Same violation as an error scores strictly lower.
    error_contract = json.loads(json.dumps(WARN_CONTRACT))
    del error_contract["columns"][1]["severity"]
    error_result = engine.validate(rows, error_contract)
    assert error_result["score"] < result["score"]
    assert error_result["passed"] is False


def test_clean_file_still_scores_100():
    rows = engine.parse_csv_text("order_id,channel,amount\n1,web,5\n")
    result = engine.validate(rows, WARN_CONTRACT)
    assert result["score"] == 100.0
    assert result["passed"] is True
    assert result["passed_with_warnings"] is False


# --- Storage, exports, share ---


def test_run_stores_warning_counts_and_split_rows(db, client):
    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id)
    run = store.get_run(db, run_id)
    assert run["errors"] == 1
    assert run["warnings"] == 1
    assert run["bad_rows"] == [2]
    assert run["warning_rows"] == [1]
    severities = {v["rule"]: v["severity"] for v in run["violations"]}
    assert severities == {"allowed": "warning", "range": "error"}


def test_share_exports_keep_warning_rows_clean(db, client):
    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id)
    resp = client.post(
        f"/runs/{run_id}/share", data={"expires_days": "7"}
    )
    assert resp.status_code in (200, 302)
    with store._connect(db) as conn:
        link_id = conn.execute(
            "SELECT id FROM share_links WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
    # Mint a known token for the link the route just created is not
    # possible (hashed); create our own link row instead.
    store.create_share_link(
        db, run_id, "test-token-123", "2999-01-01T00:00:00+00:00"
    )
    assert link_id
    anon = client
    page = anon.get("/share/test-token-123")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Warnings" in body
    assert "partner" in body

    clean = anon.get("/share/test-token-123/clean.csv").get_data(as_text=True)
    bad = anon.get("/share/test-token-123/bad.csv").get_data(as_text=True)
    assert "partner" in clean
    assert "partner" not in bad
    assert "-5" in bad
    violations = anon.get(
        "/share/test-token-123/violations.csv"
    ).get_data(as_text=True)
    assert "warning" in violations


def test_share_verdict_pass_with_warnings(db, client):
    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id, WARN_ONLY)
    store.create_share_link(
        db, run_id, "warn-token-123", "2999-01-01T00:00:00+00:00"
    )
    body = client.get("/share/warn-token-123").get_data(as_text=True)
    assert "Passed with warnings" in body
    assert "No errors found" in body


def test_run_page_pass_with_warnings_and_sections(db, client):
    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id, WARN_ONLY)
    body = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert "Pass with warnings" in body
    assert "<h2>Warnings</h2>" in body
    assert "quarter of an error" in body


# --- Alerts ---


def test_warnings_do_not_alert_by_default(db, client):
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, 0)
    run_file(db, dataset_id, WARN_ONLY)
    assert store.list_alerts(db, store.get_user(db, "owner")["id"]) == []


def test_warnings_alert_when_threshold_set(db, client):
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, None, warnings_above=0)
    run_file(db, dataset_id, WARN_ONLY)
    alerts = store.list_alerts(db, store.get_user(db, "owner")["id"])
    assert len(alerts) == 1
    assert alerts[0]["rule"] == "warnings_above"
    assert "1 warnings" in alerts[0]["message"]


def test_alert_rules_form_round_trip(db, client):
    dataset_id = make_dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"score_below": "", "errors_above": "0", "warnings_above": "3"},
    )
    assert resp.status_code == 302
    rules = store.get_alert_rules(db, dataset_id)
    assert rules == {"score_below": None, "errors_above": 0, "warnings_above": 3}
    resp = client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"score_below": "", "errors_above": "", "warnings_above": "-1"},
    )
    assert resp.status_code == 200
    assert store.get_alert_rules(db, dataset_id)["warnings_above"] == 3


# --- Dashboard and digest ---


def test_dashboard_shows_warning_count_and_stays_healthy(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, WARN_ONLY)
    body = client.get("/").get_data(as_text=True)
    assert "Healthy" in body
    assert "1 warning" in body


def test_digest_counts_warnings(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, DIRTY)
    user = store.get_user(db, "owner")
    result = digest.weekly_digest(db, user["id"])
    assert result["totals"]["warnings"] == 1
    assert result["datasets"][0]["warnings_total"] == 1
    body = client.get("/digest").get_data(as_text=True)
    assert "Warnings" in body


# --- Builder, export/import, clone, diff, sanitizer ---


def builder_form(severity="warning"):
    return {
        "dataset_name": "built",
        "col_name": ["channel", "amount"],
        "col_type": ["string", "number"],
        "col_required": ["no", "yes"],
        "col_unique": ["no", "no"],
        "col_min": ["", "0"],
        "col_max": ["", ""],
        "col_pattern": ["", ""],
        "col_allowed": ["web, store", ""],
        "col_aliases": ["", ""],
        "col_date_format": ["", ""],
        "col_severity": [severity, "error"],
    }


def test_builder_severity_picker_saves_warning_only(db, client):
    resp = client.post("/datasets/new", data=builder_form())
    assert resp.status_code == 302
    user = store.get_user(db, "owner")
    dataset = store.get_dataset(
        db, store.list_datasets(db, user["id"])[-1]["id"]
    )
    columns = {c["name"]: c for c in dataset["contract"]["columns"]}
    assert columns["channel"]["severity"] == "warning"
    assert "severity" not in columns["amount"]


def test_builder_edit_page_shows_saved_severity(db, client):
    dataset_id = make_dataset(db)
    body = client.get(f"/datasets/{dataset_id}/edit").get_data(as_text=True)
    assert 'name="col_severity"' in body
    assert 'value="warning" selected' in body


def test_export_import_round_trip_keeps_severity(db, client):
    dataset_id = make_dataset(db)
    exported = client.get(f"/datasets/{dataset_id}/contract.json")
    payload = json.loads(exported.get_data(as_text=True))
    columns = {c["name"]: c for c in payload["contract"]["columns"]}
    assert columns["channel"]["severity"] == "warning"
    assert "severity" not in columns["amount"]

    resp = client.post(
        "/datasets/import-contract",
        data={
            "contract_file": (
                io.BytesIO(exported.data),
                "contract.json",
            )
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    user = store.get_user(db, "owner")
    imported = store.get_dataset(
        db, store.list_datasets(db, user["id"])[-1]["id"]
    )
    columns = {c["name"]: c for c in imported["contract"]["columns"]}
    assert columns["channel"]["severity"] == "warning"


def test_clone_keeps_severity(db, client):
    dataset_id = make_dataset(db)
    user = store.get_user(db, "owner")
    clone_id = store.clone_dataset(db, dataset_id, user["id"])
    clone = store.get_dataset(db, clone_id)
    columns = {c["name"]: c for c in clone["contract"]["columns"]}
    assert columns["channel"]["severity"] == "warning"


def test_version_diff_reports_severity_change():
    before = {"columns": [{"name": "channel", "type": "string"}]}
    after = {
        "columns": [
            {"name": "channel", "type": "string", "severity": "warning"}
        ]
    }
    diff = contract_diff.contract_diff(before, after)
    assert diff["changed"] == [
        {"column": "channel", "changes": ["Severity: error to warning"]}
    ]


def test_checker_sanitizer_whitelists_severity():
    raw = {
        "name": "t",
        "columns": [
            {"name": "a", "type": "string", "severity": "warning"},
            {"name": "b", "type": "string", "severity": "info"},
            {"name": "c", "type": "string", "severity": "error"},
        ],
    }
    contract = checker.sanitize_contract(raw)
    columns = {c["name"]: c for c in contract["columns"]}
    assert columns["a"]["severity"] == "warning"
    assert "severity" not in columns["b"]
    assert "severity" not in columns["c"]


def test_template_and_example_contracts_default_error():
    for entry in (*checker.TEMPLATES.values(), *checker.EXAMPLES.values()):
        for column in entry["columns"]:
            assert column.get("severity") in (None, "error")


# --- Add-value affordance ---


def test_add_value_flow_new_version_and_audit(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, WARN_ONLY)
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "New values seen as warnings" in page
    assert "partner" in page

    resp = client.post(
        f"/datasets/{dataset_id}/allowed-values",
        data={"column": "channel", "value": "partner"},
    )
    assert resp.status_code == 302
    dataset = store.get_dataset(db, dataset_id)
    columns = {c["name"]: c for c in dataset["contract"]["columns"]}
    assert columns["channel"]["allowed"] == ["web", "store", "partner"]
    versions = store.list_contract_versions(
        db, dataset_id, store.get_user(db, "owner")["id"]
    )
    assert len(versions) == 2
    assert versions[0]["change_summary"] == "Allowed value added from a warning"
    with store._connect(db) as conn:
        audit = conn.execute(
            "SELECT event_type, metadata_json FROM audit_log"
            " WHERE event_type = 'allowed_value_added'"
        ).fetchall()
    assert len(audit) == 1
    assert "partner" not in audit[0]["metadata_json"]

    # The suggestion is gone and a repeat add is refused plainly.
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "New values seen as warnings" not in page
    resp = client.post(
        f"/datasets/{dataset_id}/allowed-values",
        data={"column": "channel", "value": "partner"},
    )
    assert resp.status_code == 400


def test_add_value_guards(db, client):
    dataset_id = make_dataset(db)
    user = store.get_user(db, "owner")
    # Error-severity column with an allowed list: refused.
    contract = {
        "name": "t",
        "columns": [
            {"name": "channel", "type": "string", "allowed": ["web"]}
        ],
    }
    strict_id = store.create_dataset(db, user["id"], "strict", contract)
    _v, error = store.add_allowed_value(
        db, strict_id, user["id"], "channel", "partner"
    )
    assert error and "warning-severity" in error
    # Unknown column, empty value, oversize value.
    assert store.add_allowed_value(db, dataset_id, user["id"], "nope", "x")[1]
    assert store.add_allowed_value(db, dataset_id, user["id"], "channel", "")[1]
    assert store.add_allowed_value(
        db, dataset_id, user["id"], "channel", "x" * 201
    )[1]
    # Not the owner.
    client.post("/logout")
    client.post(
        "/register", data={"username": "other", "password": "password123", "accept_beta": "1", "accept_limits": "1"}
    )
    resp = client.post(
        f"/datasets/{dataset_id}/allowed-values",
        data={"column": "channel", "value": "partner"},
    )
    assert resp.status_code == 404


# --- API responses ---


def test_ingest_and_runs_api_carry_warnings(db, client):
    dataset_id = make_dataset(db)
    page = client.post(
        "/account/api-keys", data={"name": "ci"}
    ).get_data(as_text=True)
    raw_key = re.search(r'value="(dw_live_[^"]+)"', page).group(1)
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data=WARN_ONLY,
        content_type="text/csv",
        headers={"Authorization": f"Bearer {raw_key}"},
    )
    assert resp.status_code == 201
    payload = resp.get_json()
    assert payload["passed"] is True
    assert payload["errors"] == 0
    assert payload["warnings"] == 1
    assert payload["violations"][0]["severity"] == "warning"

    runs = client.get(f"/api/datasets/{dataset_id}/runs").get_json()
    assert runs[0]["warnings"] == 1
    assert runs[0]["errors"] == 0


def test_score_alert_never_fires_on_warnings_alone(db, client):
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, 99.9, None)
    run_file(db, dataset_id, WARN_ONLY)
    assert store.list_alerts(db, store.get_user(db, "owner")["id"]) == []
    # Opting into warning alerts re-enables paging for warn-only runs.
    store.set_alert_rules(db, dataset_id, 99.9, None, warnings_above=0)
    run_file(db, dataset_id, WARN_ONLY)
    rules = {
        a["rule"] for a in store.list_alerts(db, store.get_user(db, "owner")["id"])
    }
    assert "warnings_above" in rules


def test_warning_flood_cannot_crowd_out_errors(monkeypatch):
    monkeypatch.setattr(violation_counts, "MAX_VIOLATIONS", 5)
    contract = {
        "name": "t",
        "columns": [
            {"name": "channel", "type": "string", "allowed": ["web"],
             "severity": "warning"},
            {"name": "amount", "type": "number", "min": 0},
        ],
    }
    rows = [{"channel": "partner", "amount": "1"} for _ in range(20)]
    rows.append({"channel": "web", "amount": "-1"})
    result = engine.validate(rows, contract)
    assert result["summary"] == {"errors": 1, "warnings": 20}
    assert result["bad_rows"] == [21]
    assert result["violations_truncated"] is True
    severities = [v["severity"] for v in result["violations"]]
    assert severities.count("error") == 1
    assert len(result["violations"]) == 5


def test_add_value_coherence_and_stale_run_guards(db, client):
    contract = {
        "name": "t",
        "columns": [
            {
                "name": "channel",
                "type": "string",
                "allowed": ["web"],
                "pattern": "[a-z]+",
                "severity": "warning",
            }
        ],
    }
    dataset_id = make_dataset(db, contract, name="coherent")
    user = store.get_user(db, "owner")
    _v, error = store.add_allowed_value(
        db, dataset_id, user["id"], "channel", "Partner9"
    )
    assert error and "breaks another rule" in error
    _v, error = store.add_allowed_value(
        db, dataset_id, user["id"], "channel", "partner", run_id=999999
    )
    assert error and "newer run" in error
