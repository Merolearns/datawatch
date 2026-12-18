"""Measurement assertions check stored effects, including absence of client data."""

import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import openpyxl
import pytest

import checker
import checker_parsing
import events
import events_record
import dataset_crud
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "measurement.db")
    store.init_db(path)
    return path


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def saved(db, typ=None):
    with events.connect(db) as conn:
        rows = conn.execute("SELECT * FROM measurement_events ORDER BY id").fetchall()
    result = [dict(r, properties=json.loads(r["properties_json"])) for r in rows]
    return [r for r in result if r["event_type"] == typ] if typ else result


def upload(
    client,
    text="private_header\nprivate_cell\n",
    filename="private_filename.csv",
    template="infer",
):
    data = text.encode() if isinstance(text, str) else text
    return client.post(
        "/check", data={"template": template, "file": (io.BytesIO(data), filename)}
    )


def register(client, username="measurement-user"):
    return client.post(
        "/register", data={"username": username, "password": "password123", "accept_beta": "1", "accept_limits": "1"}
    )


def dataset(db):
    uid = store.create_user(db, "owner", "not-a-real-hash")
    did = store.create_dataset(db, uid, "private_contract", {"columns": []})
    return uid, did


def result():
    return {
        "total_rows": 7,
        "score": 94.5,
        "checks_run": 8,
        "column_stats": {},
        "summary": {"errors": 1},
        "violations": [
            {
                "row": 1,
                "column": "private_header",
                "rule": "type",
                "severity": "error",
                "message": "private_message",
                "value": "private_cell",
            }
        ],
    }


def test_legacy_schema_defaults_idempotent(tmp_path):
    path = str(tmp_path / "legacy.db")
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TABLE users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password_hash TEXT,created_at TEXT); INSERT INTO users VALUES(1,'legacy','hash','2026-01-01');"
        )
    store.init_db(path)
    store.init_db(path)
    assert store.get_user_by_id(path, 1)["measurement_source"] == "organic"
    assert store.get_user(path, "legacy")["is_admin"] == 0
    with events.connect(path) as conn:
        assert (
            conn.execute("SELECT count(*) FROM measurement_events").fetchone()[0] == 0
        )
        indexes = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='index' AND name LIKE 'measurement_%'"
        ).fetchone()[0]
        # 5 original + type/user-type/pilot-type/link report indexes.
        assert indexes == 9


@pytest.mark.parametrize(
    "fn,values,expected",
    [
        (
            events.rows_bucket,
            [0, 1, 2, 10, 11, 100, 101, 1000, 1001, 10000, 10001],
            [
                "0",
                "1",
                "2-10",
                "2-10",
                "11-100",
                "11-100",
                "101-1000",
                "101-1000",
                "1001-10000",
                "1001-10000",
                "10001+",
            ],
        ),
        (
            events.violations_bucket,
            [0, 1, 2, 10, 11, 100, 101, 1000, 1001],
            [
                "0",
                "1",
                "2-10",
                "2-10",
                "11-100",
                "11-100",
                "101-1000",
                "101-1000",
                "1001+",
            ],
        ),
        (
            events.score_bucket,
            [0, 49, 49.99999999, 50, 79.99999999, 80, 89.99999999, 90, 94.99999999, 95, 99.99999999, 100],
            [
                "0-49",
                "0-49",
                "0-49",
                "50-79",
                "50-79",
                "80-89",
                "80-89",
                "90-94",
                "90-94",
                "95-99",
                "95-99",
                "100",
            ],
        ),
        (
            events.delivery_bucket,
            [0, 1, 2, 3, 4, 5, 6, 10, 11],
            ["0", "1", "2", "3", "4-5", "4-5", "6-10", "6-10", "11+"],
        ),
        (
            events.days_bucket,
            [0, 1, 2, 7, 8, 30, 31, 90, 91],
            ["0", "1", "2-7", "2-7", "8-30", "8-30", "31-90", "31-90", "91+"],
        ),
    ],
)
def test_buckets(fn, values, expected):
    assert list(map(fn, values)) == expected


def test_property_allowlist():
    props = events.sanitize(
        "checker_run_completed",
        {
            "filename": "secret.csv",
            "row_bucket": 7,
            "score_bucket": "90-94",
            "template_slug": "private-client",
            "file_type": {},
            "email": "secret@example.com",
        },
    )
    assert props == {"score_bucket": "90-94"}
    assert events.sanitize(
        "price_stated",
        {"amount_cents": 2900, "amount_bucket": "1000-4999", "response": "no", "note": "private"}
    ) == {"response": "no", "amount_bucket": "1000-4999"}
    assert events.sanitize(
        "checker_page_view", {"utm_source": "secret@example.com", "template_slug": None}
    ) == {"template_slug": None}
    with pytest.raises(ValueError):
        events.sanitize("private_event", {})


@pytest.mark.parametrize(
    "path,page",
    [("/", "landing"), ("/check", "checker"), ("/check/shopify-orders", "template")],
)
def test_page_views(client, db, path, page):
    # Use a valid current product slug so the test follows parallel template additions.
    if page == "template":
        path = "/check/" + next(iter(checker.TEMPLATES))
    response = client.get(
        path + "?utm_source=google",
        headers={"Referer": "https://www.google.com/search?q=private_query"},
    )
    assert response.status_code == 200
    e = saved(db, "checker_page_view")[-1]
    assert e["properties"]["page"] == page
    assert e["properties"]["referrer_class"] == "search"
    assert e["properties"]["utm_source"] == "google"
    assert "private_query" not in json.dumps(saved(db))
    with client.session_transaction() as sess:
        assert e["anon_id_hash"] == events.anon_hash(sess["measurement_anon"])


@pytest.mark.parametrize(
    "ref,expected",
    [
        (None, "direct"),
        ("https://localhost/something?private=value", "internal"),
        ("https://x.com/private", "social"),
        ("https://example.org/private", "other"),
    ],
)
def test_referrer_class(client, db, ref, expected):
    client.get(
        "/check?utm_source=private-client", headers={"Referer": ref} if ref else {}
    )
    props = saved(db)[-1]["properties"]
    assert props["referrer_class"] == expected
    assert "utm_source" not in props or props["utm_source"] is None
    assert "private-client" not in json.dumps(saved(db))


def test_no_identity_health_static_api_dashboard(client, db):
    for path in ("/healthz", "/static/style.css", "/api/datasets/999/runs"):
        client.get(path)
    with client.session_transaction() as sess:
        assert "measurement_anon" not in sess
    register(client)
    count = len(saved(db, "checker_page_view"))
    client.get("/")
    assert len(saved(db, "checker_page_view")) == count


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
@pytest.mark.parametrize("use_template", [False, True])
def test_checker_completed_privacy(client, db, file_type, use_template):
    content = b"private_header\nprivate_cell\n"
    if file_type == "xlsx":
        book = openpyxl.Workbook()
        book.active.append(["private_header"])
        book.active.append(["private_cell"])
        output = io.BytesIO()
        book.save(output)
        content = output.getvalue()
    template = next(iter(checker.TEMPLATES)) if use_template else "infer"
    response = upload(client, content, "private_filename." + file_type, template)
    assert response.status_code == 200
    e = saved(db, "checker_run_completed")[-1]
    assert e["properties"]["file_type"] == file_type
    assert e["properties"]["template_slug"] == (
        template if use_template else "inferred"
    )
    assert e["properties"]["row_bucket"] == "1"
    serialized = json.dumps(saved(db))
    for secret in ("private_header", "private_cell", "private_filename"):
        assert secret not in serialized
    assert b"fetch('/measurement/download'" in response.data


@pytest.mark.parametrize(
    "case,expected",
    [
        ("missing", "missing_file"),
        ("parse", "parse_error"),
        ("row", "row_cap"),
        ("rate", "rate_limited"),
        ("busy", "busy"),
        ("large", "too_large"),
    ],
)
def test_checker_failures(client, db, monkeypatch, case, expected):
    if case == "missing":
        response = client.post("/check")
    elif case == "parse":
        response = upload(client, b"\x00\x01")
    elif case == "row":
        monkeypatch.setattr(checker_parsing, "MAX_ROWS", 1)
        response = upload(client, "a\n1\n2\n")
    elif case == "rate":
        client.application.config["CHECKER_RATE_LIMIT"] = 0
        response = upload(client)
    elif case == "busy":
        client.application.config["CHECKER_MAX_CONCURRENT"] = 0
        response = upload(client)
    else:
        client.application.config["MAX_CONTENT_LENGTH"] = 32
        response = upload(client, "a\n" + "x" * 100)
    assert response.status_code in (400, 413, 429)
    assert (
        saved(db, "checker_run_failed")[-1]["properties"]["failure_class"] == expected
    )
    assert not saved(db, "checker_run_completed")


def test_download_validation_and_cap(client, db):
    body = {"kind": "clean", "template_slug": "inferred"}
    assert client.post("/measurement/download", json=body).status_code == 400
    upload(client)
    for invalid in (
        {**body, "kind": "secret"},
        {**body, "template_slug": "unknown"},
        [],
    ):
        assert client.post("/measurement/download", json=invalid).status_code == 400
    assert client.post("/measurement/download", json=body).status_code == 204
    assert saved(db, "checker_download")[-1]["properties"] == body
    with client.session_transaction() as sess:
        sess["measurement_download_times"] = [events_time()] * 60
    assert client.post("/measurement/download", json=body).status_code == 429
    with client.session_transaction() as sess:
        sess["measurement_run_at"] = 1
    assert client.post("/measurement/download", json=body).status_code == 400


def events_time():
    return datetime.now(timezone.utc).timestamp()


def test_download_csrf(client, db):
    upload(client)
    client.application.config["WTF_CSRF_ENABLED"] = True
    assert (
        client.post(
            "/measurement/download", json={"kind": "clean", "template_slug": "inferred"}
        ).status_code
        == 400
    )
    with client.session_transaction() as sess:
        from flask_wtf.csrf import generate_csrf

        with client.application.test_request_context():
            token = generate_csrf()
            from flask import session

            sess["csrf_token"] = session["csrf_token"]
    assert (
        client.post(
            "/measurement/download",
            json={"kind": "clean", "template_slug": "inferred"},
            headers={"X-CSRFToken": token},
        ).status_code
        == 204
    )


def test_signup_direct_and_failed(client, db):
    client.post("/register", data={"username": "bad", "password": "x", "accept_beta": "1", "accept_limits": "1"})
    assert not saved(db, "signup_completed")
    client.get("/register")
    h = saved(db, "checker_page_view")
    assert h == []
    register(client)
    e = saved(db, "signup_completed")[0]
    assert e["properties"]["signup_source"] == "direct"
    assert e["user_id"] and e["anon_id_hash"]
    register(client)
    assert len(saved(db, "signup_completed")) == 1


@pytest.mark.parametrize("claim", ["register", "login", "signed_in"])
def test_checker_claim_origin(client, db, claim):
    if claim != "register":
        register(client)
        if claim == "login":
            client.post("/logout")
    upload(client)
    contract = {
        "name": "private_contract",
        "columns": [{"name": "a", "type": "string"}],
    }
    client.post("/check/save", data={"contract": json.dumps(contract)})
    if claim == "register":
        register(client)
    elif claim == "login":
        client.post(
            "/login", data={"username": "measurement-user", "password": "password123"}
        )
    e = saved(db, "contract_saved")[-1]
    assert e["properties"]["origin"] == "inferred"
    assert e["properties"]["template_slug"] == "inferred"
    if claim == "register":
        signup = saved(db, "signup_completed")[-1]
        assert signup["properties"]["signup_source"] == "checker_save"
        assert (
            signup["anon_id_hash"]
            == saved(db, "checker_run_completed")[0]["anon_id_hash"]
        )


def test_template_signup(client, db):
    template = next(iter(checker.TEMPLATES))
    client.get("/check/" + template)
    register(client)
    assert saved(db, "signup_completed")[0]["properties"] == {
        "signup_source": "template_page",
        "template_slug": template,
    }


def test_contract_second_clone_and_manual_context(client, db):
    register(client)
    response = client.post(
        "/datasets/new",
        data={
            "dataset_name": "private",
            "col_name": ["a"],
            "col_type": ["string"],
            "col_required": ["no"],
            "col_unique": ["no"],
            "col_min": [""],
            "col_max": [""],
            "col_pattern": [""],
            "col_allowed": [""],
        },
    )
    assert response.status_code == 302
    first = saved(db, "contract_saved")[0]
    assert first["properties"]["is_first_contract"] is True
    assert first["properties"]["origin"] == "manual"
    store.clone_dataset(db, first["dataset_id"], first["user_id"])
    second = saved(db, "contract_saved")[1]
    assert second["properties"]["origin"] == "clone"
    assert second["properties"]["contract_count_bucket"] == "2"
    assert (
        saved(db, "second_contract_created")[0]["properties"]["days_from_first_bucket"]
        == "0"
    )


@pytest.mark.parametrize(
    "source,expected",
    [
        ("manual", "manual"),
        ("scheduled", "scheduled"),
        ("api", "api"),
        ("url", "fetch"),
        ("fetch", "fetch"),
        ("something", "other"),
    ],
)
def test_run_sources(db, source, expected):
    uid, did = dataset(db)
    store.save_run(db, did, "private_filename", result(), source=source)
    e = saved(db, "contract_run")[0]
    assert e["user_id"] == uid
    assert e["properties"]["run_source"] == expected
    assert e["properties"]["row_bucket"] == "2-10"
    assert e["properties"]["violation_bucket"] == "1"
    assert e["properties"]["score_bucket"] == "90-94"
    assert "private_" not in json.dumps(saved(db))


def test_repeat_distinct_days_once_and_retention(db, monkeypatch):
    uid, did = dataset(db)
    for day in (1, 1, 2, 3, 3, 4):
        monkeypatch.setattr(
            dataset_crud, "_utc_now", lambda day=day: f"2026-12-{day:02d}T12:00:00+00:00"
        )
        store.save_run(db, did, "private_filename", result())
    assert [
        e["properties"]["delivery_index_bucket"] for e in saved(db, "contract_run")
    ] == ["1", "1", "2", "3", "3", "4-5"]
    assert len(saved(db, "contract_repeat_3")) == 1
    assert (
        saved(db, "contract_repeat_3")[0]["properties"]["days_from_first_bucket"]
        == "2-7"
    )
    # Removing raw history must not re-emit the lifetime milestone.
    with events.connect(db) as conn:
        events.prune(conn, "2028-02-01T00:00:00+00:00")
    for day in (1, 2, 3):
        monkeypatch.setattr(
            dataset_crud, "_utc_now", lambda day=day: f"2028-01-{day:02d}T12:00:00+00:00"
        )
        store.save_run(db, did, "private_filename", result())
    assert not saved(db, "contract_repeat_3")


def test_store_events_transaction_rolls_back(db):
    uid, did = dataset(db)

    def fail(conn, run_id, checked):
        raise RuntimeError("forced product transaction failure")

    with pytest.raises(RuntimeError):
        store.save_run(db, did, "private_filename", result(), on_save=fail)
    assert not saved(db, "contract_run")
    assert store.list_runs(db, did) == []


def test_share_open_and_alert_dedupe(client, db):
    register(client)
    uid = store.get_user(db, "measurement-user")["id"]
    did = store.create_dataset(db, uid, "private", {"columns": []})
    rid = store.save_run(db, did, "private_filename", result())
    token = "private_share_token"
    expiry = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    link = store.create_share_link(db, rid, token, expiry)
    assert saved(db, "share_link_created")[0]["properties"]["expiry_days"] == "7"
    assert client.get("/share/" + token).status_code == 200
    assert saved(db, "share_link_opened")[0]["properties"] == {
        "open_kind": "first",
        "viewer_kind": "owner",
    }
    other = client.application.test_client()
    assert other.get("/share/" + token).status_code == 200
    e = saved(db, "share_link_opened")[1]
    assert e["properties"] == {"open_kind": "repeat", "viewer_kind": "non_owner"}
    # A viewer's anonymous identity must never become the owner's signup linkage.
    assert e["anon_id_hash"] is None
    store.revoke_share_link(db, link, rid, uid)
    assert other.get("/share/" + token).status_code == 404
    store.create_share_link(db, rid, "expired", "2000-01-01T00:00:00+00:00")
    assert other.get("/share/expired").status_code == 404
    assert len(saved(db, "share_link_opened")) == 2
    assert store.create_alert(
        db, did, rid, "freshness_missed", "private_message", dedupe_key="once"
    )
    assert (
        store.create_alert(
            db, did, rid, "freshness_missed", "private_message", dedupe_key="once"
        )
        is None
    )
    assert len(saved(db, "alert_fired")) == 1
    assert "private_" not in json.dumps(saved(db))


def test_source_backfill_and_admin(db, capsys):
    uid, did = dataset(db)
    with events.connect(db) as conn:
        events.record(
            conn, "checker_page_view", {"page": "landing"}, anon_id_hash="a" * 64
        )
        events.record(conn, "signup_completed", {}, user_id=uid, anon_id_hash="a" * 64)
        events.set_source(conn, uid, "pilot")
    assert all(e["source"] == "organic" for e in saved(db))
    store.save_run(db, did, "private", result())
    assert saved(db, "contract_run")[0]["source"] == "pilot"
    events.main(
        [
            "set-source",
            "--db",
            db,
            "--user-id",
            str(uid),
            "--source",
            "pilot",
            "--backfill",
        ]
    )
    assert all(e["source"] == "pilot" for e in saved(db))
    events.main(["set-admin", "--db", db, "--username", "owner"])
    assert store.get_user_by_id(db, uid)["is_admin"] == 1
    events.main(["set-admin", "--db", db, "--user-id", str(uid), "--revoke"])
    assert store.get_user_by_id(db, uid)["is_admin"] == 0
    assert "owner" not in capsys.readouterr().out


def test_pilot_changed_values_only(db):
    uid, _ = dataset(db)
    values = dict(
        user_id=uid,
        label="Private pilot label",
        stage="activated",
        stated_price_cents=2900,
        price_response="stated",
        paid_amount_cents=2900,
        hand_fixes_remaining="Private fix",
        note="Private note",
    )
    with events.connect(db) as conn:
        pid = events.pilot_upsert(conn, **values)
        events.pilot_upsert(conn, **values)
        events.pilot_upsert(
            conn, **dict(values, label="Updated label", note="Another note")
        )
    for typ in ("pilot_stage_changed", "price_stated", "paid_pilot_started"):
        assert len(saved(db, typ)) == 1
        assert saved(db, typ)[0]["pilot_id"] == pid
        assert saved(db, typ)[0]["source"] == "pilot"
    assert "Private" not in json.dumps(saved(db))
    with events.connect(db) as conn:
        events.pilot_upsert(conn, **dict(values, stage="priced", price_response="no"))
    assert len(saved(db, "pilot_stage_changed")) == 2
    assert saved(db, "price_stated")[-1]["properties"] == {"response": "no"}


@pytest.mark.parametrize(
    "fields",
    [
        {"stage": "invalid"},
        {"paid_amount_cents": -1},
        {"price_response": "stated"},
        {"note": "x" * 2001},
    ],
)
def test_pilot_validation(db, fields):
    with events.connect(db) as conn, pytest.raises(ValueError):
        events.pilot_upsert(conn, label="Pilot", **fields)


def test_report_math_snapshot_and_decision(db, monkeypatch):
    monkeypatch.setattr(
        events,
        "retention_cutoff",
        lambda timestamp=None: datetime(2025, 1, 1, tzinfo=timezone.utc),
    )
    uid, did = dataset(db)
    with events.connect(db) as conn:
        conn.execute("DELETE FROM measurement_events")
        pid = events.pilot_upsert(
            conn,
            user_id=uid,
            label="Pilot A",
            stage="repeat",
            price_response="stated",
            stated_price_cents=2900,
            hand_fixes_remaining="One mapping",
            note="Clarify delivery",
        )
        conn.execute("DELETE FROM measurement_events")
        stamp = "2026-12-08T00:00:00+00:00"
        template = next(iter(checker.TEMPLATES))
        for _ in range(2):
            events.record(
                conn,
                "checker_page_view",
                {"template_slug": template, "page": "template"},
                anon_id_hash="a" * 64,
                occurred_at=stamp,
            )
        events.record(
            conn,
            "checker_run_completed",
            {"template_slug": template},
            anon_id_hash="a" * 64,
            occurred_at=stamp,
        )
        events.record(
            conn,
            "signup_completed",
            {"template_slug": template},
            user_id=uid,
            anon_id_hash="a" * 64,
            occurred_at=stamp,
        )
        events.record(
            conn,
            "checker_run_completed",
            {},
            anon_id_hash="b" * 64,
            occurred_at="2026-12-01T00:00:00+00:00",
        )
        for day in (7, 8, 9):
            events.record(
                conn,
                "contract_run",
                {"run_source": "manual"},
                user_id=uid,
                dataset_id=did,
                pilot_id=pid,
                source="pilot",
                occurred_at=f"2026-12-{day:02d}T00:00:00+00:00",
            )
        # Explicit pilot snapshot for fixtures whose account remains organic.
        conn.execute(
            "UPDATE measurement_events SET source='pilot' WHERE event_type='contract_run'"
        )
        events.record(
            conn,
            "share_link_opened",
            {"viewer_kind": "non_owner"},
            pilot_id=pid,
            source="pilot",
            occurred_at=stamp,
        )
        events.record(
            conn,
            "checker_run_failed",
            {"failure_class": "parse_error"},
            occurred_at=stamp,
        )
        text = events.report(conn, "2026-12-13", True)
        assert "2026-12-07 to 2026-12-14" in text
        assert "checker runs: 1 | 1 | +0" in text
        assert text.index("repeat-3 contracts:") < text.index("checker runs:")
        assert text.index("stated prices:") < text.index("signups:")
        assert "page view | 1 (n/a) | 0 (n/a)" in text
        assert "checker run completed | 1 (100.0%) | 0 (n/a)" in text
        assert f"organic | {template} | 2 | 1 | 0 | 1" in text
        assert "deliveries=True, forwarded=True, price_or_paid=True" in text
        assert "One mapping" in text and "Clarify delivery" in text
        assert '"parse_error": 1' in text
        assert "No decision recorded." in text
        assert "MRR: not available" in text
        assert (
            conn.execute(
                "SELECT value FROM measurement_weekly_aggregates WHERE metric='funnel:page view' AND source='organic'"
            ).fetchone()[0]
            == 1
        )
        count = conn.execute(
            "SELECT count(*) FROM measurement_weekly_aggregates"
        ).fetchone()[0]
        events.report(conn, "2026-12-07", True)
        assert (
            conn.execute(
                "SELECT count(*) FROM measurement_weekly_aggregates"
            ).fetchone()[0]
            == count
        )
    events.main(
        [
            "set-decision",
            "--db",
            db,
            "--week",
            "2026-12-13",
            "--decision",
            "Run another pilot",
        ]
    )
    with events.connect(db) as conn:
        assert "Decision: Run another pilot" in events.report(conn, "2026-12-07")


def test_admin_route(client, db):
    assert client.get("/admin/measurement").status_code == 404
    register(client)
    assert client.get("/admin/measurement").status_code == 404
    uid = store.get_user(db, "measurement-user")["id"]
    events.main(["set-admin", "--db", db, "--user-id", str(uid)])
    events.main(
        [
            "set-decision",
            "--db",
            db,
            "--week",
            "2026-12-07",
            "--decision",
            "<script>private</script>",
        ]
    )
    response = client.get("/admin/measurement?week=2026-12-12")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert b"<script>private" not in response.data
    assert b"&lt;script&gt;" in response.data
    assert client.get("/admin/measurement?week=bad").status_code == 400


def test_retention_calendar_boundary(db):
    with events.connect(db) as conn:
        for stamp in (
            "2025-02-28T11:59:59+00:00",
            "2025-02-28T12:00:00+00:00",
            "2025-03-01T00:00:00+00:00",
        ):
            events.record(conn, "checker_run_failed", {}, occurred_at=stamp)
        conn.execute(
            "INSERT INTO measurement_weekly_aggregates VALUES ('2020-01-06','organic','test',1,?)",
            (events.now(),),
        )
        conn.execute(
            "INSERT INTO measurement_weekly_decisions VALUES ('2020-01-06','Retain',?)",
            (events.now(),),
        )
        assert events.prune(conn, "2026-03-31T12:00:00+00:00") == 1
        assert (
            conn.execute("SELECT count(*) FROM measurement_events").fetchone()[0] == 2
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM measurement_weekly_aggregates"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM measurement_weekly_decisions"
            ).fetchone()[0]
            == 1
        )


def test_deletion_export_and_identity_reuse(db):
    uid, did = dataset(db)
    with events.connect(db) as conn:
        events.record(
            conn, "checker_run_completed", {"row_bucket": "2-10"}, anon_id_hash="a" * 64
        )
        events.record(conn, "signup_completed", {}, user_id=uid, anon_id_hash="a" * 64)
        events.pilot_upsert(
            conn,
            user_id=uid,
            label="Private label",
            note="Private note",
            hand_fixes_remaining="Private fixes",
            stage="paid",
            paid_amount_cents=2900,
        )
    exported = store.export_account(db, uid)
    assert exported["account"]["measurement_source"] == "organic"
    assert exported["measurement_events"]
    assert exported["pilot_record"]["paid_amount_cents"] == 2900
    assert "password_hash" not in json.dumps(exported)
    assert "ip_hash" not in json.dumps(exported)
    assert "a" * 64 not in json.dumps(exported)
    assert store.delete_dataset(db, did, uid)
    assert all(e["dataset_id"] is None for e in saved(db))
    new_did = store.create_dataset(db, uid, "new", {"columns": []})
    assert saved(db, "contract_saved")[0]["dataset_id"] is None
    assert store.delete_account(db, uid)
    assert all(
        e["user_id"] is None
        and e["dataset_id"] is None
        and e["anon_id_hash"] is None
        and e["pilot_id"] is None
        for e in saved(db)
    )
    with events.connect(db) as conn:
        pilot = dict(conn.execute("SELECT * FROM pilot_records").fetchone())
        assert pilot["label"] == "Deleted account"
        assert (
            pilot["note"] is None
            and pilot["hand_fixes_remaining"] is None
            and pilot["user_id"] is None
        )
        assert pilot["stage"] == "paid" and pilot["paid_amount_cents"] == 2900
    reused = store.create_user(db, "owner", "new-hash")
    assert store.export_account(db, reused)["measurement_events"] == []
    assert store.export_account(db, reused)["pilot_record"] is None
    assert store.get_dataset(db, new_did) is None


def test_measurement_failure_does_not_break_response(client, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("private failure content")

    monkeypatch.setattr(events, "record", fail)
    monkeypatch.setattr(events_record, "record", fail)
    assert client.get("/check").status_code == 200
    assert upload(client).status_code == 200


def test_privacy_disclosure(client):
    text = client.get("/privacy").get_data(as_text=True)
    for phrase in (
        "13 calendar months",
        "weekly aggregates",
        "existing session cookie",
        "pilot",
        "anonymiz",
        "third-party analytics",
    ):
        assert phrase in text


@pytest.mark.parametrize(
    "argv",
    [
        ["set-source", "--user-id", "999", "--source", "pilot"],
        ["set-decision", "--week", "bad", "--decision", "x"],
        ["pilot-upsert", "--label", "x", "--paid-amount-cents", "-1"],
    ],
)
def test_cli_errors(db, argv):
    with pytest.raises(SystemExit) as exc:
        events.main([*argv, "--db", db])
    assert exc.value.code == 2


def test_unlinked_pilot_upsert_is_idempotent(db):
    with events.connect(db) as conn:
        first = events.pilot_upsert(conn, label="Unlinked prospect", stage="recruited")
        second = events.pilot_upsert(conn, label="Unlinked prospect", stage="activated")
        assert first == second
        assert conn.execute("SELECT count(*) FROM pilot_records").fetchone()[0] == 1


def test_report_active_stage_week_comparison_and_distinct_paid(db, monkeypatch):
    monkeypatch.setattr(
        events,
        "retention_cutoff",
        lambda timestamp=None: datetime(2025, 1, 1, tzinfo=timezone.utc),
    )
    with events.connect(db) as conn:
        pid = events.pilot_upsert(conn, label="Pilot")
        conn.execute("DELETE FROM measurement_events")
        for typ, props, stamp in [
            (
                "pilot_stage_changed",
                {"stage": "activated"},
                "2026-12-01T00:00:00+00:00",
            ),
            ("pilot_stage_changed", {"stage": "repeat"}, "2026-12-08T00:00:00+00:00"),
            ("paid_pilot_started", {"amount_bucket": "1000-4999"}, "2026-12-08T00:00:00+00:00"),
            ("paid_pilot_started", {"amount_bucket": "1000-4999"}, "2026-12-09T00:00:00+00:00"),
        ]:
            events.record(
                conn, typ, props, pilot_id=pid, source="pilot", occurred_at=stamp
            )
        text = events.report(conn, "2026-12-07")
        assert "paid pilots: 1 | 0 | +1" in text
        assert "active pilots repeat: 1 | 0 | +1" in text
        assert "active pilots activated: 0 | 1 | -1" in text


def test_repeat_utc_days(db):
    uid, did = dataset(db)
    with events.connect(db) as conn:
        for timestamp in ("2026-12-01T23:00:00-02:00", "2026-12-02T02:00:00+00:00"):
            events.contract_run(conn, did, result(), "manual", timestamp)
    assert [
        e["properties"]["delivery_index_bucket"] for e in saved(db, "contract_run")
    ] == ["1", "1"]


def test_invalid_template_does_not_create_anon_cookie(client):
    assert client.get("/check/not-a-template").status_code == 404
    with client.session_transaction() as sess:
        assert "measurement_anon" not in sess


def test_context_isolation_and_no_raw_failure_logging(client, db, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise RuntimeError("private-sensitive-details")

    monkeypatch.setattr(events, "record", fail)
    monkeypatch.setattr(events_record, "record", fail)
    client.get("/check")
    assert "RuntimeError" in caplog.text
    assert "private-sensitive-details" not in caplog.text
    assert events.context.get() == {}


def test_beacon_refuses_cross_origin(client):
    upload(client)
    assert (
        client.post(
            "/measurement/download",
            json={"kind": "clean", "template_slug": "inferred"},
            headers={"Origin": "https://other.example"},
        ).status_code
        == 400
    )


def test_delivery_index_survives_raw_and_product_retention(db, monkeypatch):
    uid, did = dataset(db)
    for day in (1, 2):
        monkeypatch.setattr(
            dataset_crud, "_utc_now", lambda day=day: f"2026-01-{day:02d}T12:00:00+00:00"
        )
        store.save_run(db, did, "private", result())
    store.set_retention(db, did, uid, max_runs=1)
    store.prune_runs(db, did)
    with events.connect(db) as conn:
        events.prune(conn, "2028-01-01T00:00:00+00:00")
    monkeypatch.setattr(dataset_crud, "_utc_now", lambda: "2028-01-01T12:00:00+00:00")
    store.save_run(db, did, "private", result())
    assert saved(db, "contract_run")[-1]["properties"]["delivery_index_bucket"] == "3"
    assert (
        saved(db, "contract_repeat_3")[-1]["properties"]["days_from_first_bucket"]
        == "91+"
    )


def test_beacon_allows_https_termination_on_same_host(client):
    upload(client)
    response = client.post(
        "/measurement/download",
        json={"kind": "clean", "template_slug": "inferred"},
        headers={"Origin": "https://localhost"},
    )
    assert response.status_code == 204


def test_first_oversized_request_gets_anonymous_failure(tmp_path):
    path = str(tmp_path / "first-request.db")
    app = create_app(path)
    app.config.update(TESTING=True, MAX_CONTENT_LENGTH=32)
    client = app.test_client()
    assert upload(client, "a\n" + "x" * 100).status_code == 413
    e = saved(path, "checker_run_failed")[-1]
    assert e["properties"]["failure_class"] == "too_large"
    assert e["anon_id_hash"]


def test_download_listener_sends_only_allowlisted_payload(client, tmp_path):
    import re
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("Node is needed for the download listener runtime check")
    response = upload(client)
    script = re.split(
        r'<script(?: nonce="[^"]+")?>', response.get_data(as_text=True)
    )[-1].split("</script>")[0]
    runner = tmp_path / "measurement-beacon.js"
    runner.write_text(
        """
const assert = require('assert');
let clicked, captured;
globalThis.document = {
  querySelectorAll: () => [{dataset:{download:'clean'},addEventListener:(name,callback)=>{clicked=callback;}}],
  querySelector: () => ({value:'csrf-test-token'})
};
globalThis.fetch = (url, options) => {captured={url,options}; return Promise.resolve();};
"""
        + script
        + """
clicked();
assert.equal(captured.url, '/measurement/download');
assert.equal(captured.options.method, 'POST');
assert.equal(captured.options.credentials, 'same-origin');
assert.equal(captured.options.headers['X-CSRFToken'], 'csrf-test-token');
assert.deepEqual(JSON.parse(captured.options.body), {kind:'clean',template_slug:'inferred'});
"""
    )
    subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True)


def test_archive_uses_saved_aggregates_without_replacing_them(db):
    with events.connect(db) as conn:
        conn.execute(
            "INSERT INTO measurement_weekly_aggregates VALUES ('2020-01-06','organic','checker runs',12,?)",
            (events.now(),),
        )
        text = events.report(conn, "2020-01-08", True)
        assert "Saved weekly aggregates" in text
        assert "organic | checker runs | 12" in text
        assert "Counts unavailable" not in text
        assert (
            conn.execute("SELECT value FROM measurement_weekly_aggregates").fetchone()[
                0
            ]
            == 12
        )
        assert "Counts unavailable" in events.report(conn, "2020-01-13")


def test_shared_anon_cookie_never_exports_or_retags_other_account(db):
    first = store.create_user(db, "first", "hash")
    second = store.create_user(db, "second", "hash")
    shared = "a" * 64
    with events.connect(db) as conn:
        events.record(
            conn, "checker_page_view", {"page": "landing"}, anon_id_hash=shared
        )
        events.record(
            conn,
            "signup_completed",
            {"signup_source": "direct"},
            user_id=first,
            anon_id_hash=shared,
        )
        events.record(
            conn,
            "signup_completed",
            {"signup_source": "template_page"},
            user_id=second,
            anon_id_hash=shared,
        )
        events.set_source(conn, first, "pilot", backfill=True)
    assert saved(db, "signup_completed")[1]["source"] == "organic"
    exported = store.export_account(db, first)
    assert (
        len(
            [
                e
                for e in exported["measurement_events"]
                if e["event_type"] == "signup_completed"
            ]
        )
        == 1
    )
    store.delete_account(db, first)
    other = saved(db, "signup_completed")[1]
    assert other["user_id"] == second and other["anon_id_hash"] == shared


def test_legacy_delivery_and_contract_counters_backfill(db):
    uid, did = dataset(db)
    with events.connect(db) as conn:
        conn.execute("DELETE FROM measurement_events")
        conn.execute(
            "UPDATE users SET measurement_contract_count=0, measurement_first_contract_at=NULL WHERE id=?",
            (uid,),
        )
        conn.execute(
            "UPDATE datasets SET measurement_delivery_count=0, measurement_first_delivery_day=NULL, measurement_last_delivery_day=NULL, measurement_repeat_3=0 WHERE id=?",
            (did,),
        )
        for stamp in (
            "2026-12-01T12:00:00+00:00",
            "2026-12-01T18:00:00+00:00",
            "2026-12-03T12:00:00+00:00",
        ):
            conn.execute(
                "INSERT INTO runs (dataset_id, filename, score, errors, warnings, total_rows, checks_run, column_stats_json, created_at) VALUES (?, 'legacy.csv', 100, 0, 0, 1, 1, '{}', ?)",
                (did, stamp),
            )
    store.init_db(db)
    with events.connect(db) as conn:
        user = conn.execute(
            "SELECT measurement_contract_count, measurement_first_contract_at FROM users WHERE id=?",
            (uid,),
        ).fetchone()
        row = conn.execute(
            "SELECT measurement_delivery_count, measurement_first_delivery_day, measurement_last_delivery_day, measurement_repeat_3 FROM datasets WHERE id=?",
            (did,),
        ).fetchone()
    assert user[0] == 1 and user[1]
    assert tuple(row) == (2, "2026-12-01", "2026-12-03", 0)
    store.save_run(db, did, "next.csv", result())
    assert saved(db, "contract_run")[0]["properties"]["delivery_index_bucket"] == "3"
    assert len(saved(db, "contract_repeat_3")) == 1


def test_contract_milestones_are_lifetime_after_deletion(db):
    uid, first = dataset(db)
    assert store.delete_dataset(db, first, uid)
    second = store.create_dataset(db, uid, "second", {"columns": []})
    saves = saved(db, "contract_saved")
    assert saves[-1]["properties"]["is_first_contract"] is False
    assert saves[-1]["properties"]["contract_count_bucket"] == "2"
    assert len(saved(db, "second_contract_created")) == 1
    assert store.delete_dataset(db, second, uid)
    store.create_dataset(db, uid, "third", {"columns": []})
    assert saved(db, "contract_saved")[-1]["properties"]["contract_count_bucket"] == "3"
    assert len(saved(db, "second_contract_created")) == 1


def test_pilot_id_update_and_paid_correction(db):
    with events.connect(db) as conn:
        first = events.pilot_upsert(conn, label="Same label", paid_amount_cents=0)
        assert not saved(db, "paid_pilot_started")
        events.pilot_upsert(
            conn, pilot_id=first, label="Same label", paid_amount_cents=2900
        )
        second = events.pilot_upsert(
            conn, pilot_id=first, label="Same label", paid_amount_cents=3900
        )
        assert second == first
        row = conn.execute(
            "SELECT paid_amount_cents FROM pilot_records WHERE id=?", (first,)
        ).fetchone()
        assert row[0] == 3900
    assert len(saved(db, "paid_pilot_started")) == 1
    events.main(
        [
            "pilot-upsert",
            "--db",
            db,
            "--pilot-id",
            str(first),
            "--label",
            "Renamed pilot",
            "--stage",
            "repeat",
        ]
    )
    with events.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM pilot_records").fetchone()[0] == 1


def test_scheduled_rechecks_are_not_deliveries(db, monkeypatch):
    uid, did = dataset(db)
    plan = [
        (1, "manual"),
        (2, "scheduled"),
        (3, "scheduled"),
        (4, "manual"),
        (5, "api"),
    ]
    for day, source in plan:
        monkeypatch.setattr(
            dataset_crud, "_utc_now", lambda day=day: f"2026-12-{day:02d}T12:00:00+00:00"
        )
        store.save_run(db, did, "private_filename", result(), source=source)
    assert [
        e["properties"]["delivery_index_bucket"] for e in saved(db, "contract_run")
    ] == ["1", "1", "1", "2", "3"]
    assert len(saved(db, "contract_repeat_3")) == 1


def test_measurement_failure_does_not_break_product_writes(db, monkeypatch):
    uid = store.create_user(db, "owner", "not-a-real-hash")

    def fail(*args, **kwargs):
        raise RuntimeError("measurement store unavailable")

    monkeypatch.setattr(events, "record", fail)
    monkeypatch.setattr(events_record, "record", fail)
    did = store.create_dataset(db, uid, "contract", {"columns": []})
    assert store.get_dataset(db, did) is not None
    rid = store.save_run(db, did, "private_filename", result())
    assert rid
    assert store.list_runs(db, did)
