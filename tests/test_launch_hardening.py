import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

import auth
import checker
import engine
import violation_counts
import parser_caps
import monitor
import profile
import recurring
import store
from app import create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    assert client.post(
        "/register", data={"username": "owner", "password": "password123"}
    ).status_code == 302
    return client


def make_dataset(db, contract=None, name="orders"):
    user = store.get_user(db, "owner")
    return store.create_dataset(
        db,
        user["id"],
        name,
        contract or {"name": name, "columns": [{"name": "status", "allowed": ["ok"]}]},
    )


def make_key(client):
    page = client.post("/account/api-keys", data={"name": "ci"}).text
    return re.search(r'value="(dw_live_[^"]+)"', page).group(1)


def test_parser_caps_are_explicit(monkeypatch):
    monkeypatch.setattr(parser_caps, "MAX_ROWS", 2)
    with pytest.raises(ValueError, match="data rows"):
        engine.parse_csv_text("a\n1\n2\n3\n")

    monkeypatch.setattr(parser_caps, "MAX_ROWS", 20)
    monkeypatch.setattr(parser_caps, "MAX_SCANNED_ROWS", 3)
    with pytest.raises(ValueError, match="scanned rows"):
        engine.parse_csv_text("a\n\n\n1\n")

    monkeypatch.setattr(parser_caps, "MAX_SCANNED_ROWS", 25)
    monkeypatch.setattr(parser_caps, "MAX_HEADER", 2)
    with pytest.raises(ValueError, match="header columns"):
        engine.parse_csv_text("a,b,c\n1,2,3\n")

    monkeypatch.setattr(parser_caps, "MAX_HEADER", 200)
    monkeypatch.setattr(parser_caps, "MAX_RAW_WIDTH", 3)
    with pytest.raises(ValueError, match="raw CSV row"):
        engine.parse_csv_text("a\n1,2,3,4\n")

    monkeypatch.setattr(parser_caps, "MAX_RAW_WIDTH", 1000)
    monkeypatch.setattr(parser_caps, "MAX_CELL", 3)
    with pytest.raises(ValueError, match="CSV cell"):
        engine.parse_csv_text("a\n1234\n")

    monkeypatch.setattr(parser_caps, "MAX_CELL", 50)
    monkeypatch.setattr(parser_caps, "MAX_TEXT", 5)
    with pytest.raises(ValueError, match="text characters|cell text"):
        engine.parse_csv_text("a\n12345\n")

    monkeypatch.setattr(parser_caps, "MAX_TEXT", 5000)
    monkeypatch.setattr(parser_caps, "MAX_CELLS", 3)
    with pytest.raises(ValueError, match="cells"):
        engine.parse_csv_text("a,b\n1,2\n3,4\n")


def test_contract_caps_are_central(db, client):
    too_many = {"columns": [{"name": f"c{i}"} for i in range(engine.MAX_COLUMNS + 1)]}
    with pytest.raises(ValueError, match="up to 100 columns"):
        engine.validate_contract(too_many)
    with pytest.raises(ValueError, match="Dataset name"):
        engine.validate_contract({"columns": []}, name="x" * 121)
    with pytest.raises(ValueError, match="Column names"):
        engine.validate_contract({"columns": [{"name": "x" * 101}]})
    with pytest.raises(ValueError, match="listed twice"):
        engine.validate_contract({"columns": [{"name": "a"}, {"name": "a"}]})
    with pytest.raises(ValueError, match="Invalid column type"):
        engine.validate_contract({"columns": [{"name": "a", "type": "blob"}]})
    with pytest.raises(ValueError, match="allowed values"):
        engine.validate_contract(
            {"columns": [{"name": "a", "allowed": ["x"] * 101}]}
        )
    with pytest.raises(ValueError, match="Allowed values can have up to 200"):
        engine.validate_contract(
            {"columns": [{"name": "a", "allowed": ["x" * 201]}]}
        )
    with pytest.raises(ValueError, match="finite number"):
        engine.validate_contract(
            {"columns": [{"name": "a", "type": "number", "min": float("inf")}]}
        )

    user = store.get_user(db, "owner")
    with pytest.raises(ValueError, match="up to 100 columns"):
        store.create_dataset(db, user["id"], "wide", too_many)

    form = {
        "dataset_name": "wide",
        "col_name": [f"c{i}" for i in range(101)],
        "col_type": ["string"] * 101,
        "col_required": ["no"] * 101,
        "col_unique": ["no"] * 101,
        "col_min": [""] * 101,
        "col_max": [""] * 101,
        "col_pattern": [""] * 101,
        "col_allowed": [""] * 101,
    }
    response = client.post("/datasets/new", data=form)
    assert response.status_code == 200
    assert b"up to 100 columns" in response.data


def test_exact_score_with_capped_retained_violations(monkeypatch):
    monkeypatch.setattr(violation_counts, "MAX_VIOLATIONS", 3)
    rows = [{"status": "bad"} for _ in range(10)]
    result = engine.validate(rows, {"columns": [{"name": "status", "allowed": ["ok"]}]})
    assert result["summary"]["errors"] == 10
    assert result["violations_total"] == 10
    assert len(result["violations"]) == 3
    assert result["violations_truncated"] is True
    assert result["bad_rows"] == list(range(1, 11))
    assert result["violations_summary"] == [
        {"column": "status", "rule": "allowed", "severity": "error", "count": 10}
    ]
    assert result["checks_run"] == 30
    assert result["score"] == 66.7
    assert result["passed"] is False


def test_stored_truncation_and_exact_share_split(db, client):
    dataset_id = make_dataset(db)
    text = "status\n" + "bad\n" * 5001 + "ok\n"
    run_id, result = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), text, "many.csv"
    )
    assert result["violations_total"] == 5001
    assert len(result["violations"]) == 5000
    assert result["violations_truncated"] is True
    assert result["bad_rows"] == list(range(1, 5002))

    saved = store.get_run(db, run_id)
    assert saved["errors"] == 5001
    assert saved["violations_total"] == 5001
    assert len(saved["violations"]) == 5000

    owner_export = client.get(f"/runs/{run_id}/export")
    assert owner_export.headers["Cache-Control"] == "no-store"
    exported = list(csv.reader(io.StringIO(owner_export.text)))
    assert exported[-1][1] == "truncated"
    assert "Retained 5,000 of 5,001 violations" in exported[-1][3]

    token = "share-token-for-hardening-test"
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    store.create_share_link(db, run_id, token, expires)
    anon = client.application.test_client()
    page = anon.get(f"/share/{token}")
    assert page.headers["Cache-Control"] == "no-store"
    assert "Showing 200 of 5001 violations" in page.text
    assert "The CSV contains 5000 violations" in page.text

    clean = list(csv.reader(io.StringIO(anon.get(f"/share/{token}/clean.csv").text)))
    bad = list(csv.reader(io.StringIO(anon.get(f"/share/{token}/bad.csv").text)))
    violations = list(
        csv.reader(io.StringIO(anon.get(f"/share/{token}/violations.csv").text))
    )
    assert clean == [["status"], ["ok"]]
    assert len(bad) == 5002
    assert violations[-1][2] == "truncated"
    assert "Retained 5,000 of 5,001 violations" in violations[-1][4]


def test_profile_top_values_are_bounded():
    long_value = "x" * 2000
    result = profile.profile_columns(
        [{"note": long_value}], {"columns": [{"name": "note", "type": "string"}]}
    )
    top = result["note"]["top_values"][0]["value"]
    assert len(top) == 1000
    assert top.endswith(" [truncated]")


def test_signup_limits_and_existing_user_login(app, db):
    app.config.update(SIGNUP_RATE_LIMIT=2, SIGNUP_GLOBAL_HOURLY=2)
    client = app.test_client()
    for username in ("one", "two"):
        assert client.post(
            "/register", data={"username": username, "password": "password123"}
        ).status_code == 302
        assert client.post("/logout").status_code == 302
    limited = client.post(
        "/register", data={"username": "three", "password": "password123"}
    )
    assert limited.status_code == 429

    fresh = app.test_client()
    absurd = fresh.post(
        "/register", data={"username": "x" * 257, "password": "password123"}
    )
    assert absurd.status_code == 200
    assert b"up to 256 characters" in absurd.data
    long_name = fresh.post(
        "/register", data={"username": "x" * 65, "password": "password123"}
    )
    assert b"3 to 64 characters" in long_name.data
    long_password = fresh.post(
        "/register", data={"username": "valid", "password": "x" * 257}
    )
    assert b"maximum of 256 characters" in long_password.data

    legacy_name = "legacy-" + "x" * 80
    legacy_password = "x" * 300
    store.create_user(db, legacy_name, auth.hash_password(legacy_password))
    login = app.test_client().post(
        "/login", data={"username": legacy_name, "password": legacy_password}
    )
    assert login.status_code == 302


def test_signup_process_gate_and_concurrency_config(app):
    app.config.update(SIGNUP_RATE_LIMIT=100, SIGNUP_GLOBAL_HOURLY=1)
    first = app.test_client().post(
        "/register", data={"username": "first", "password": "password123"}
    )
    assert first.status_code == 302
    second = app.test_client().post(
        "/register", data={"username": "second", "password": "password123"}
    )
    assert second.status_code == 429
    assert app.extensions["signup_gate"]["active"] == 0


def test_post_only_logout_and_authenticated_no_store(app, client, db):
    dataset_id = make_dataset(db)
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), "status\nok\n", "ok.csv"
    )
    for path in (
        "/",
        "/datasets/new",
        f"/datasets/{dataset_id}",
        f"/runs/{run_id}",
        "/alerts",
        "/account",
        "/account/export",
        f"/runs/{run_id}/export",
    ):
        response = client.get(path)
        assert response.headers["Cache-Control"] == "no-store", path

    api = app.test_client().post(
        f"/api/datasets/{dataset_id}/ingest",
        data="status\nok\n",
        headers={"X-API-Key": make_key(client)},
    )
    assert api.status_code == 201
    assert api.headers["Cache-Control"] == "no-store"

    assert client.get("/logout").status_code == 405
    assert client.get("/").status_code == 200
    assert b"Your datasets" in client.get("/").data
    logout = client.post("/logout")
    assert logout.status_code == 302
    assert logout.headers["Cache-Control"] == "no-store"


def test_logout_requires_csrf(app):
    app.config["WTF_CSRF_ENABLED"] = True
    client = app.test_client()
    page = client.get("/register").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    assert client.post(
        "/register",
        data={
            "username": "csrf-owner",
            "password": "password123",
            "csrf_token": token,
        },
    ).status_code == 302
    assert client.post("/logout").status_code == 400
    page = client.get("/").text
    token = re.search(r'action="/logout">\s*<input[^>]+value="([^"]+)"', page).group(1)
    assert client.post("/logout", data={"csrf_token": token}).status_code == 302


def test_legacy_idempotency_replay_is_not_trusted(db, client):
    dataset_id = make_dataset(db)
    key = make_key(client)
    headers = {"X-API-Key": key, "Idempotency-Key": "legacy-key"}
    first = client.post(
        f"/api/datasets/{dataset_id}/ingest", data="status\nok\n", headers=headers
    )
    assert first.status_code == 201
    with store._connect(db) as conn:
        conn.execute("UPDATE ingest_idempotency SET payload_hash = NULL")
    replay = client.post(
        f"/api/datasets/{dataset_id}/ingest", data="status\nok\n", headers=headers
    )
    assert replay.status_code == 409
    assert "legacy Idempotency-Key" in replay.json["error"]
    assert len(store.list_runs(db, dataset_id)) == 1


def test_invalid_token_throttling_keeps_valid_traffic_working(app, db, client):
    app.config.update(INVALID_TOKEN_LIMIT=2, INVALID_TOKEN_WINDOW=900)
    dataset_id = make_dataset(db)
    key = make_key(client)
    anon = app.test_client()
    url = f"/api/datasets/{dataset_id}/ingest"
    assert anon.post(url, data="status\nok\n").status_code == 401
    assert anon.post(
        url, data="status\nok\n", headers={"X-API-Key": "bad"}
    ).status_code == 401
    assert anon.post(
        url, data="status\nok\n", headers={"X-API-Key": "bad-again"}
    ).status_code == 429
    valid = anon.post(url, data="status\nok\n", headers={"X-API-Key": key})
    assert valid.status_code == 201

    run_id = valid.json["run_id"]
    token = "valid-share-token"
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    store.create_share_link(db, run_id, token, expires)
    assert anon.get("/share/bad-one").status_code == 404
    assert anon.get("/share/bad-two").status_code == 404
    assert anon.get("/share/bad-three").status_code == 429
    assert anon.get(f"/share/{token}").status_code == 200


def test_csv_safe_broad_prefixes():
    dangerous = [
        "=a",
        "+a",
        "-a",
        "@a",
        "\ta",
        "\ra",
        "\na",
        "\va",
        "\fa",
        "\ufeff=a",
        "\u200b=a",
        "\u00a0=a",
        "\u3000=a",
        "\u0001=a",
        "＝a",
        "＋a",
        "－a",
        "＠a",
        " \u200b ＝a",
    ]
    for value in dangerous:
        assert recurring._csv_safe(value) == "'" + value
    assert recurring._csv_safe("ordinary") == "ordinary"
    assert recurring._csv_safe("a=b") == "a=b"
    assert recurring._csv_safe("2026-12-12") == "2026-12-12"


def test_slack_payload_escapes_user_text():
    payload = monitor.webhook_payload(
        {"id": 7, "name": "<!channel> *orders* @all"},
        {
            "id": 9,
            "rule": "errors_above",
            "message": "<https://example.com|click> _now_ `code` ~gone~ & done",
        },
    )
    assert payload["mrkdwn"] is False
    assert payload["parse"] == "none"
    assert payload["link_names"] == 0
    assert "<!channel>" not in payload["text"]
    assert "&lt;!channel&gt;" in payload["text"]
    assert "*orders*" not in payload["text"]
    assert "@all" not in payload["text"]
    assert "<https://example.com|click>" not in payload["text"]
    assert "&amp; done" in payload["text"]
    assert payload["dataset"]["name"] == "<!channel> *orders* @all"


def test_checker_truncation_is_exact_and_disclosed(app, monkeypatch):
    contract = {"columns": [{"name": "status", "allowed": ["ok"]}]}
    # Exercise the same merge path used by template custom checks.
    counts = engine.ViolationCounts()
    result = engine.validate(
        [{"status": "bad"} for _ in range(6000)], contract, counts=counts
    )
    assert result["violations_total"] == 6000
    assert len(result["violations"]) == 5000
    assert result["bad_rows"] == list(range(1, 6001))

    client = app.test_client()
    response = client.post(
        "/check",
        data={
            "template": "hubspot-contacts",
            "file": (io.BytesIO(("Email,Lifecycle stage\n" + "bad,Nope\n" * 2000).encode()), "x.csv"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert b"Errors: 4000" in response.data
    assert b"Rows with errors: 2000" in response.data
    payload = json.loads(
        re.search(
            rb'<script type="application/json" id="check-payload">(.*?)</script>',
            response.data,
            re.S,
        ).group(1)
    )
    assert payload["bad"] == list(range(1, 2001))
    assert checker.MAX_ROWS == 2000

    monkeypatch.setattr(violation_counts, "MAX_VIOLATIONS", 3)
    _contract, merged, _info = checker.run_check(
        "shopify-products",
        "products.csv",
        ["Title", "URL handle", "Status", "Published on online store"],
        [["", "", "Nope", "maybe"] for _ in range(10)],
    )
    assert merged["violations_total"] == 30
    assert len(merged["violations"]) == 3
    assert merged["violations_truncated"] is True
    assert merged["bad_rows"] == list(range(1, 11))
    assert merged["summary"]["errors"] == 30
