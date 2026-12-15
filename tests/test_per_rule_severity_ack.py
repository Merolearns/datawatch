"""Track Z: per-rule severity overrides and warning acknowledge.

A column may override severity per rule kind, cross-field rules
carry their own severity, and the owner can acknowledge a warning
group so it stops nagging: still listed and marked, but zero score
weight and excluded from warning counts, badges, digest totals, and
warning alerts, with the exclusion disclosed.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

import checker
import contract_diff
import digest
import engine
import monitor
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel",
            "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
WARN_ONLY = "order_id,channel,amount\n1,partner,10\n2,web,5\n"
TWO_WARN = "order_id,channel,amount\n1,partner,10\n2,affiliate,5\n"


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
    return store.create_dataset(db, user["id"], name, contract or CONTRACT)


def owner_id(db):
    return store.get_user(db, "owner")["id"]


def run_file(db, dataset_id, text=WARN_ONLY, source="manual"):
    dataset = store.get_dataset(db, dataset_id)
    return monitor.execute_run(db, dataset, text, "orders.csv", source=source)


def acknowledge(db, dataset_id, **kwargs):
    kwargs.setdefault("column_name", "channel")
    kwargs.setdefault("rule", "allowed")
    kwargs.setdefault("value", "partner")
    return store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), **kwargs
    )


# --- Engine: per-rule overrides ---


def test_override_makes_one_rule_warning_on_error_column():
    result = engine.validate(engine.parse_csv_text(WARN_ONLY), CONTRACT)
    assert result["summary"] == {"errors": 0, "warnings": 1}
    assert result["passed"] is True
    assert result["violations"][0]["severity"] == "warning"


def test_override_makes_one_rule_error_on_warning_column():
    contract = {
        "name": "t",
        "columns": [{
            "name": "amount", "type": "number", "required": True,
            "min": 0, "severity": "warning",
            "severity_rules": {"range": "error"},
        }],
    }
    result = engine.validate([{"amount": "-1"}, {"amount": ""}], contract)
    by_rule = {v["rule"]: v["severity"] for v in result["violations"]}
    assert by_rule == {"range": "error", "required": "warning"}
    assert result["summary"] == {"errors": 1, "warnings": 1}
    assert result["bad_rows"] == [1]
    assert result["warning_rows"] == [2]


def test_every_rule_kind_override():
    contract = {
        "name": "t",
        "columns": [{
            "name": "code", "type": "integer", "required": True,
            "unique": True, "min": 10, "max": 20,
            "pattern": "[0-9]+", "allowed": ["11", "12"],
            "severity_rules": {
                "required": "warning", "type": "warning",
                "range": "warning", "pattern": "warning",
                "allowed": "warning", "unique": "warning",
            },
        }],
    }
    rows = [{"code": ""}, {"code": "x"}, {"code": "5"},
            {"code": "5"}, {"code": "99"}]
    result = engine.validate(rows, contract)
    assert result["summary"]["errors"] == 0
    assert result["summary"]["warnings"] > 0
    assert all(v["severity"] == "warning" for v in result["violations"])


def test_missing_override_both_directions():
    warning_column = {
        "name": "t",
        "columns": [{
            "name": "channel", "type": "string", "severity": "warning",
            "severity_rules": {"missing": "error"},
        }],
    }
    result = engine.validate([{"other": "x"}], warning_column)
    assert result["violations"][0]["rule"] == "missing_column"
    assert result["violations"][0]["severity"] == "error"

    error_column = {
        "name": "t",
        "columns": [{
            "name": "channel", "type": "string",
            "severity_rules": {"missing": "warning"},
        }],
    }
    result = engine.validate([{"other": "x"}], error_column)
    assert result["violations"][0]["severity"] == "warning"
    assert result["passed"] is True


def test_invalid_severity_rules_rejected():
    for overrides in (
        {"bogus": "warning"},
        {"allowed": "loud"},
        "warning",
        {"missing_column": "warning"},
    ):
        contract = {
            "name": "t",
            "columns": [{
                "name": "channel", "type": "string",
                "severity_rules": overrides,
            }],
        }
        with pytest.raises(ValueError):
            engine.validate_contract(contract)


def test_alias_conflict_stays_error():
    contract = {
        "name": "t",
        "columns": [{
            "name": "email", "type": "string", "aliases": ["Email"],
            "severity": "warning",
            "severity_rules": {"missing": "warning"},
        }],
    }
    result = engine.validate([{"email": "a", "Email": "b"}], contract)
    conflicts = [v for v in result["violations"]
                 if v["rule"] == "alias_conflict"]
    assert conflicts and conflicts[0]["severity"] == "error"


def test_cross_rule_warning_severity():
    contract = {
        "name": "t",
        "columns": [
            {"name": "issue", "type": "date"},
            {"name": "due", "type": "date"},
        ],
        "cross_rules": [{
            "kind": "date_order", "left": "issue", "right": "due",
            "severity": "warning",
        }],
    }
    result = engine.validate(
        [{"issue": "2026-01-02", "due": "2026-01-01"}], contract
    )
    assert result["summary"] == {"errors": 0, "warnings": 1}
    assert result["passed"] is True
    assert result["passed_with_warnings"] is True
    assert result["bad_rows"] == []
    assert result["cross_errors"] == 0
    assert result["cross_warnings"] == 1
    assert result["score"] < 100


def test_cross_rule_invalid_severity_rejected():
    contract = {
        "name": "t",
        "columns": [
            {"name": "a", "type": "number"},
            {"name": "b", "type": "number"},
        ],
        "cross_rules": [{
            "kind": "compare", "left": "a", "op": "lte", "right": "b",
            "severity": "loud",
        }],
    }
    with pytest.raises(ValueError):
        engine.validate_contract(contract)


def test_acknowledged_matcher_zero_weight_and_disclosed():
    rows = engine.parse_csv_text(TWO_WARN)
    plain = engine.validate(rows, CONTRACT)
    acked = engine.validate(
        rows, CONTRACT,
        acknowledged=lambda col, rule, value, *rest: value == "partner",
    )
    assert plain["summary"] == {"errors": 0, "warnings": 2}
    assert acked["summary"] == {"errors": 0, "warnings": 1}
    assert acked["acknowledged_warnings"] == 1
    assert acked["score"] > plain["score"]
    assert acked["warning_rows"] == [2]
    assert acked["acknowledged_warning_rows"] == [1]
    marked = [v for v in acked["violations"] if v.get("acknowledged")]
    assert len(marked) == 1 and marked[0]["value"] == "partner"
    groups = {(g["rule"], bool(g.get("acknowledged"))): g["count"]
              for g in acked["violations_summary"]}
    assert groups == {("allowed", False): 1, ("allowed", True): 1}
    stats = acked["column_stats"]["channel"]
    assert stats["warnings"] == 1
    assert stats["acknowledged_warnings"] == 1


# --- Store and monitor: acknowledge lifecycle ---


def test_acknowledge_excludes_counts_score_and_alerts(db, client):
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, 99.0, None, 0)
    run_id, result = run_file(db, dataset_id)
    assert result["summary"]["warnings"] == 1
    assert store.list_alerts(db, owner_id(db))

    ack_id, error = acknowledge(db, dataset_id, note="known partner")
    assert error is None and ack_id
    alerts_before = len(store.list_alerts(db, owner_id(db)))
    run_id, result = run_file(db, dataset_id)
    assert result["summary"] == {"errors": 0, "warnings": 0}
    assert result["acknowledged_warnings"] == 1
    assert result["score"] == 100.0
    assert result["passed_with_warnings"] is False
    assert len(store.list_alerts(db, owner_id(db))) == alerts_before

    run = store.get_run(db, run_id)
    assert run["warnings"] == 0
    assert run["acknowledged_warnings"] == 1
    assert run["violations"][0]["acknowledged"] is True

    audit = store.list_audit_log(
        db, dataset_id=dataset_id, event_type="warning_acknowledged"
    )
    assert len(audit) == 1
    assert audit[0]["metadata"]["scope"] == "until_contract_change"
    assert "partner" not in json.dumps(audit[0]["metadata"])
    assert "known partner" not in json.dumps(audit[0]["metadata"])


def test_acknowledge_value_specific_vs_all_values(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, TWO_WARN)
    ack_id, error = acknowledge(db, dataset_id)
    assert error is None
    _run_id, result = run_file(db, dataset_id, TWO_WARN)
    assert result["summary"]["warnings"] == 1
    assert result["acknowledged_warnings"] == 1

    other_id = make_dataset(db, name="other")
    run_file(db, other_id, TWO_WARN)
    ack_id, error = acknowledge(db, other_id, value=None)
    assert error is None
    _run_id, result = run_file(db, other_id, TWO_WARN)
    assert result["summary"]["warnings"] == 0
    assert result["acknowledged_warnings"] == 2


def test_next_delivery_scope_consumed_once(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = acknowledge(db, dataset_id, scope="next_delivery")
    assert error is None
    # Scheduled re-check shows it acknowledged but does not consume.
    _run_id, result = run_file(db, dataset_id, source="scheduled")
    assert result["acknowledged_warnings"] == 1
    acks = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    assert acks[0]["status"] == "active"
    # The next delivery is covered, then it reactivates.
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 1
    acks = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    assert acks[0]["status"] == "used"
    _run_id, result = run_file(db, dataset_id)
    assert result["summary"]["warnings"] == 1
    assert result["acknowledged_warnings"] == 0


def test_days_30_expiry(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    past = datetime.now(timezone.utc) - timedelta(days=31)
    ack_id, error = acknowledge(db, dataset_id, scope="days_30", now=past)
    assert error is None
    acks = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    assert acks[0]["status"] == "expired"
    _run_id, result = run_file(db, dataset_id)
    assert result["summary"]["warnings"] == 1
    assert result["acknowledged_warnings"] == 0


def test_contract_change_reactivates(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = acknowledge(db, dataset_id)
    assert error is None
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 1
    changed = json.loads(json.dumps(CONTRACT))
    changed["columns"][2]["min"] = -1
    store.update_dataset_contract(
        db, dataset_id, owner_id(db), "orders", changed
    )
    acks = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    assert acks[0]["status"] == "contract changed"
    _run_id, result = run_file(db, dataset_id)
    assert result["summary"]["warnings"] == 1
    assert result["acknowledged_warnings"] == 0


def test_revoke_reactivates_and_audits(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = acknowledge(db, dataset_id)
    assert error is None
    assert store.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    assert not store.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    _run_id, result = run_file(db, dataset_id)
    assert result["summary"]["warnings"] == 1
    audit = store.list_audit_log(
        db, dataset_id=dataset_id,
        event_type="warning_acknowledgement_revoked",
    )
    assert len(audit) == 1


def test_acknowledge_guards(db, client):
    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id)
    # Error rule cannot be acknowledged.
    _id, error = acknowledge(
        db, dataset_id, column_name="amount", rule="range", value="-5"
    )
    assert error and "Only warnings" in error
    # Unknown column and bad scope.
    _id, error = acknowledge(db, dataset_id, column_name="nope")
    assert error
    _id, error = acknowledge(db, dataset_id, scope="forever")
    assert error
    # Stale run guard.
    _id, error = acknowledge(db, dataset_id, run_id=run_id + 99)
    assert error and "newer run" in error
    # Duplicate active acknowledgement.
    ack_id, error = acknowledge(db, dataset_id, run_id=run_id)
    assert error is None
    _id, error = acknowledge(db, dataset_id)
    assert error and "already acknowledged" in error
    # Non-owner cannot acknowledge or list.
    _id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db) + 99, "channel", "allowed",
        value="affiliate",
    )
    assert error
    assert store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db) + 99
    ) is None


def test_cross_warning_acknowledgeable(db, client):
    contract = {
        "name": "invoices",
        "columns": [
            {"name": "issue", "type": "date"},
            {"name": "due", "type": "date"},
        ],
        "cross_rules": [{
            "kind": "date_order", "left": "issue", "right": "due",
            "severity": "warning",
        }],
    }
    dataset_id = make_dataset(db, contract, name="invoices")
    text = "issue,due\n2026-01-02,2026-01-01\n"
    run_file(db, dataset_id, text)
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "due", "date_order", value=None
    )
    assert error is None
    _run_id, result = run_file(db, dataset_id, text)
    assert result["summary"]["warnings"] == 0
    assert result["acknowledged_warnings"] == 1


def test_health_and_digest_exclude_with_disclosure(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    acknowledge(db, dataset_id)
    run_file(db, dataset_id)
    health = store.dataset_health(db, owner_id(db))
    row = next(r for r in health if r["id"] == dataset_id)
    assert row["last_warnings"] == 0
    assert row["last_acknowledged_warnings"] == 1
    weekly = digest.weekly_digest(db, owner_id(db))
    assert weekly["totals"]["warnings"] == 1
    assert weekly["totals"]["acknowledged_warnings"] == 1
    entry = next(r for r in weekly["datasets"] if r["id"] == dataset_id)
    assert entry["warnings_total"] == 1
    assert entry["acknowledged_warnings_total"] == 1


def test_delete_dataset_cascades_acknowledgements(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    acknowledge(db, dataset_id)
    assert store.delete_dataset(db, dataset_id, owner_id(db))
    assert store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    ) is None


# --- App surfaces ---


def builder_form(contract):
    form = {"dataset_name": contract["name"]}
    for column in contract["columns"]:
        form.setdefault("col_name", []).append(column["name"])
        form.setdefault("col_type", []).append(column.get("type", "string"))
        form.setdefault("col_required", []).append(
            "yes" if column.get("required") else "no"
        )
        form.setdefault("col_unique", []).append(
            "yes" if column.get("unique") else "no"
        )
        form.setdefault("col_min", []).append(
            "" if column.get("min") is None else str(column["min"])
        )
        form.setdefault("col_max", []).append(
            "" if column.get("max") is None else str(column["max"])
        )
        form.setdefault("col_pattern", []).append(column.get("pattern") or "")
        form.setdefault("col_allowed", []).append(
            ", ".join(column.get("allowed") or [])
        )
        form.setdefault("col_aliases", []).append(
            ", ".join(column.get("aliases") or [])
        )
        form.setdefault("col_date_format", []).append(
            column.get("date_format") or ""
        )
        form.setdefault("col_severity", []).append(
            column.get("severity") or "error"
        )
        for kind in engine.SEVERITY_RULES:
            form.setdefault(f"col_severity_{kind}", []).append(
                (column.get("severity_rules") or {}).get(kind, "")
            )
    for rule in contract.get("cross_rules") or []:
        form.setdefault("rule_kind", []).append(rule["kind"])
        form.setdefault("rule_left", []).append(
            rule.get("left") or rule.get("when_column") or ""
        )
        form.setdefault("rule_op", []).append(rule.get("op") or "lte")
        form.setdefault("rule_right", []).append(
            rule.get("right") or rule.get("column") or ""
        )
        form.setdefault("rule_result", []).append(rule.get("result") or "")
        form.setdefault("rule_tolerance", []).append(
            "" if rule.get("tolerance") is None else str(rule["tolerance"])
        )
        form.setdefault("rule_relative_tolerance", []).append(
            "" if rule.get("relative_tolerance") is None
            else str(rule["relative_tolerance"])
        )
        form.setdefault("rule_when_value", []).append(
            rule.get("when_value") or ""
        )
        form.setdefault("rule_severity", []).append(
            rule.get("severity") or "error"
        )
    return form


def test_builder_round_trip_per_rule_and_cross_severity(db, client):
    contract = {
        "name": "invoices",
        "columns": [
            {"name": "issue", "type": "date"},
            {"name": "due", "type": "date",
             "severity_rules": {"missing": "warning"}},
            {"name": "channel", "type": "string",
             "allowed": ["web"],
             "severity_rules": {"allowed": "warning"}},
        ],
        "cross_rules": [{
            "kind": "date_order", "left": "issue", "right": "due",
            "severity": "warning",
        }],
    }
    resp = client.post("/datasets/new", data=builder_form(contract))
    assert resp.status_code == 302
    datasets = store.list_datasets(db, owner_id(db))
    saved = store.get_dataset(db, datasets[0]["id"])["contract"]
    by_name = {c["name"]: c for c in saved["columns"]}
    assert by_name["due"]["severity_rules"] == {"missing": "warning"}
    assert by_name["channel"]["severity_rules"] == {"allowed": "warning"}
    assert "severity_rules" not in by_name["issue"]
    assert saved["cross_rules"][0]["severity"] == "warning"
    # Edit page prefills the overrides and the rule severity.
    page = client.get(f"/datasets/{datasets[0]['id']}/edit")
    assert page.status_code == 200
    assert b"Per-rule severity" in page.data


def test_export_import_and_sanitizer_carry_overrides(db, client):
    contract = {
        "name": "invoices",
        "columns": [
            {"name": "issue", "type": "date"},
            {"name": "due", "type": "date",
             "severity_rules": {"missing": "warning"}},
        ],
        "cross_rules": [{
            "kind": "date_order", "left": "issue", "right": "due",
            "severity": "warning",
        }],
    }
    dataset_id = make_dataset(db, contract, name="invoices")
    resp = client.get(f"/datasets/{dataset_id}/contract.json")
    payload = json.loads(resp.data)
    exported = payload["contract"]
    assert exported["columns"][1]["severity_rules"] == {
        "missing": "warning"
    }
    assert exported["cross_rules"][0]["severity"] == "warning"

    resp = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, owner_id(db))
    imported = store.get_dataset(db, datasets[0]["id"])["contract"]
    assert imported["columns"][1]["severity_rules"] == {
        "missing": "warning"
    }
    assert imported["cross_rules"][0]["severity"] == "warning"

    cleaned = checker.sanitize_contract({
        "name": "x",
        "columns": [{
            "name": "channel", "type": "string",
            "severity_rules": {"allowed": "warning"},
        }],
    })
    assert cleaned["columns"][0]["severity_rules"] == {
        "allowed": "warning"
    }
    # An invalid override is never silently dropped: dropping an
    # error override on a warning column would downgrade the rule.
    assert checker.sanitize_contract({
        "name": "x",
        "columns": [{
            "name": "channel", "type": "string",
            "severity": "warning",
            "severity_rules": {"allowed": "loud"},
        }],
    }) is None
    assert checker.sanitize_contract({
        "name": "x",
        "columns": [{
            "name": "channel", "type": "string",
            "severity_rules": {"bogus": "warning"},
        }],
    }) is None


def test_diff_and_clone_carry_overrides(db, client):
    before = {
        "name": "t",
        "columns": [{"name": "channel", "type": "string"}],
    }
    after = {
        "name": "t",
        "columns": [{
            "name": "channel", "type": "string",
            "severity_rules": {"allowed": "warning", "missing": "error"},
        }],
        "cross_rules": [{
            "kind": "required_if", "when_column": "channel",
            "when_value": "web", "column": "channel",
            "severity": "warning",
        }],
    }
    # required_if on itself is invalid as a contract; diff is a pure
    # comparison, so use a two-column variant for the cross rule.
    after["columns"].append({"name": "paid_at", "type": "date"})
    after["cross_rules"][0]["column"] = "paid_at"
    diff = contract_diff.contract_diff(before, after)
    changes = diff["changed"][0]["changes"]
    assert any(
        change.startswith("Per-rule severity:")
        and "allowed warning" in change
        for change in changes
    )
    assert diff["cross_rules_added"]
    assert diff["cross_rules_added"][0].endswith("(warning)")

    dataset_id = make_dataset(db, after, name="t")
    clone_id = store.clone_dataset(db, dataset_id, owner_id(db))
    cloned = store.get_dataset(db, clone_id)["contract"]
    assert cloned["columns"][0]["severity_rules"] == {
        "allowed": "warning", "missing": "error",
    }
    assert cloned["cross_rules"][0]["severity"] == "warning"


def test_dataset_page_acknowledge_flow_and_run_page(db, client):
    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id)
    page = client.get(f"/datasets/{dataset_id}")
    assert b"Warning acknowledgements" in page.data
    assert b"Acknowledge" in page.data
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements",
        data={
            "column": "channel", "rule": "allowed", "value": "partner",
            "value_scope": "value", "scope": "days_30",
            "note": "known", "run_id": str(run_id),
        },
    )
    assert resp.status_code == 302
    page = client.get(f"/datasets/{dataset_id}")
    assert b"active" in page.data
    assert b"Revoke" in page.data

    run_id, _result = run_file(db, dataset_id)
    page = client.get(f"/runs/{run_id}")
    assert b"Acknowledged warnings: 1" in page.data
    assert b"acknowledged" in page.data

    acks = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{acks[0]['id']}/revoke"
    )
    assert resp.status_code == 302
    _run_id, result = run_file(db, dataset_id)
    assert result["summary"]["warnings"] == 1


def test_share_page_marks_acknowledged(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    acknowledge(db, dataset_id)
    run_id, _result = run_file(db, dataset_id)
    store.create_share_link(
        db, run_id, "ack-share-token",
        (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    )
    page = client.get("/share/ack-share-token")
    assert page.status_code == 200
    assert b"Acknowledged warnings" in page.data
    assert b"acknowledged by owner" in page.data
    assert b"Passed with warnings" not in page.data


def test_api_runs_and_ingest_acknowledged_counts(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    acknowledge(db, dataset_id)
    run_file(db, dataset_id)
    resp = client.get(f"/api/datasets/{dataset_id}/runs")
    runs = resp.get_json()
    assert runs[0]["warnings"] == 0
    assert runs[0]["acknowledged_warnings"] == 1


def test_add_value_uses_effective_allowed_severity(db, client):
    # Column error, allowed rule warning: one-click add works.
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    suggestions = store.warning_allowed_suggestions(
        db, dataset_id, CONTRACT
    )
    assert suggestions and suggestions[0]["value"] == "partner"
    version, error = store.add_allowed_value(
        db, dataset_id, owner_id(db), "channel", "partner"
    )
    assert error is None and version

    # Column warning, allowed rule error: one-click add is blocked.
    contract = {
        "name": "strict",
        "columns": [{
            "name": "channel", "type": "string", "allowed": ["web"],
            "severity": "warning",
            "severity_rules": {"allowed": "error"},
        }],
    }
    strict_id = make_dataset(db, contract, name="strict")
    _version, error = store.add_allowed_value(
        db, strict_id, owner_id(db), "channel", "partner"
    )
    assert error and "warning-severity" in error


def test_acknowledge_requires_observed_warning(db, client):
    dataset_id = make_dataset(db)
    # No run yet: nothing observed, nothing to acknowledge.
    _id, error = acknowledge(db, dataset_id)
    assert error and "latest run" in error
    run_file(db, dataset_id)
    # A value that never appeared cannot be pre-acknowledged.
    _id, error = acknowledge(db, dataset_id, value="never-seen")
    assert error and "not on the latest run" in error


def test_acknowledge_overlap_rejected(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, TWO_WARN)
    ack_id, error = acknowledge(db, dataset_id)
    assert error is None
    _id, error = acknowledge(db, dataset_id, value=None)
    assert error and "overlapping" in error


def test_cross_acknowledge_value_specific_rejected(db, client):
    contract = {
        "name": "invoices",
        "columns": [
            {"name": "issue", "type": "date"},
            {"name": "due", "type": "date"},
        ],
        "cross_rules": [{
            "kind": "date_order", "left": "issue", "right": "due",
            "severity": "warning",
        }],
    }
    dataset_id = make_dataset(db, contract, name="invoices")
    run_file(db, dataset_id, "issue,due\n2026-01-02,2026-01-01\n")
    _id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "due", "date_order",
        value="2026-01-01",
    )
    assert error and "whole" in error
