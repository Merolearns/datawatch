import io
import json
import time

import openpyxl
import pytest

import engine
import events
import monitor
import onboarding
import datasets
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "onboarding.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed_client(client):
    client.post(
        "/register",
        data={"username": "onboarding-user", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
    )
    return client


def saved_events(db, event_type=None):
    with events.connect(db) as conn:
        rows = conn.execute(
            "SELECT * FROM measurement_events ORDER BY id"
        ).fetchall()
    result = [
        dict(row, properties=json.loads(row["properties_json"])) for row in rows
    ]
    if event_type:
        return [row for row in result if row["event_type"] == event_type]
    return result


def user_id(db):
    return store.get_user(db, "onboarding-user")["id"]


def good_rows(count=24):
    statuses = ["posted", "pending", "reconciled"]
    rows = []
    for index in range(count):
        rows.append(
            [
                str(1000 + index),
                f"2026-01-{(index % 28) + 1:02d}",
                f"Vendor {index}",
                f"{100 + index}.25",
                statuses[index % len(statuses)],
                "receipts@example.com" if index % 2 else "",
            ]
        )
    return rows


def test_dashboard_guided_start_and_empty_states(authed_client):
    page = authed_client.get("/")

    assert page.status_code == 200
    assert b"Start with one recurring file" in page.data
    assert b"Check a file free" in page.data
    assert b"Save the contract" in page.data
    assert b"Schedule or share" in page.data
    assert b"Try the sample bookkeeping file" in page.data
    assert b"No runs yet" in page.data
    assert b"No alerts yet" in page.data
    assert b"fictional demo data" in page.data


def test_sample_lifecycle_is_labeled_idempotent_and_one_click_delete(
    authed_client, db
):
    created = authed_client.post("/datasets/sample", follow_redirects=False)
    assert created.status_code == 302
    run_id = int(created.location.rstrip("/").split("/")[-1])

    datasets = store.list_datasets(db, user_id(db))
    assert len(datasets) == 1
    dataset = datasets[0]
    assert dataset["name"] == onboarding.SAMPLE_DATASET_NAME
    assert dataset["is_sample"] is True
    assert dataset["run_count"] == 1
    assert store.get_alert_rules(db, dataset["id"])["errors_above"] == 0
    alerts = store.list_alerts(db, user_id(db))
    assert len(alerts) == 1
    assert alerts[0]["run_id"] == run_id

    run_page = authed_client.get(created.location)
    assert b"Sample report" in run_page.data
    assert b"fictional demo bookkeeping data" in run_page.data
    assert b"No share links yet" in run_page.data
    assert b"Delete sample" in run_page.data

    repeated = authed_client.post("/datasets/sample", follow_redirects=False)
    assert repeated.status_code == 302
    assert repeated.location == created.location
    assert len(store.list_datasets(db, user_id(db))) == 1
    assert len(store.list_runs(db, dataset["id"])) == 1

    dashboard = authed_client.get("/")
    assert b"Sample dataset" in dashboard.data
    assert b'<span class="badge">Sample</span>' in dashboard.data

    deleted = authed_client.post(
        f"/datasets/{dataset['id']}/sample-delete", follow_redirects=False
    )
    assert deleted.status_code == 302
    assert store.list_datasets(db, user_id(db)) == []
    assert store.list_alerts(db, user_id(db)) == []
    assert b"Start with one recurring file" in authed_client.get("/").data


def test_sample_delete_refuses_real_and_other_users_datasets(
    authed_client, db, tmp_path
):
    real_id = store.create_dataset(
        db,
        user_id(db),
        "Real contract",
        {"name": "Real contract", "columns": [{"name": "amount"}]},
    )
    assert (
        authed_client.post(f"/datasets/{real_id}/sample-delete").status_code
        == 404
    )
    assert store.get_dataset(db, real_id) is not None

    authed_client.post("/datasets/sample")
    sample_id = onboarding.find_sample_dataset(db, user_id(db))["id"]

    other_app = create_app(db)
    other_app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    other = other_app.test_client()
    other.post(
        "/register",
        data={"username": "other-user", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
    )
    assert other.post(f"/datasets/{sample_id}/sample-delete").status_code == 404
    assert store.get_dataset(db, sample_id) is not None


def test_sample_activity_does_not_inflate_activation_measurement(
    authed_client, db
):
    created = authed_client.post("/datasets/sample", follow_redirects=False)
    run_id = int(created.location.rstrip("/").split("/")[-1])
    dataset_id = onboarding.find_sample_dataset(db, user_id(db))["id"]

    share = authed_client.post(
        f"/runs/{run_id}/share", data={"expires_days": "7"}
    )
    assert share.status_code == 200
    link = store.list_share_links(db, run_id)[0]
    store.record_share_open(db, link["id"])

    assert len(saved_events(db, "sample_dataset_created")) == 1
    assert saved_events(db, "contract_saved") == []
    assert saved_events(db, "contract_run") == []
    assert saved_events(db, "alert_fired") == []
    assert saved_events(db, "share_link_created") == []
    assert saved_events(db, "share_link_opened") == []

    real_id = store.create_dataset(
        db,
        user_id(db),
        "Real contract",
        {"name": "Real contract", "columns": [{"name": "amount"}]},
    )
    assert real_id != dataset_id
    first = saved_events(db, "contract_saved")[0]
    assert first["properties"]["is_first_contract"] is True
    assert saved_events(db, "second_contract_created") == []


def test_clone_and_edit_sample_become_real_contracts(authed_client, db):
    authed_client.post("/datasets/sample")
    sample = onboarding.find_sample_dataset(db, user_id(db))

    clone_id = store.clone_dataset(db, sample["id"], user_id(db), "My contract")
    clone = store.get_dataset(db, clone_id)
    assert clone["is_sample"] is False
    assert "sample" not in clone["contract"]
    first = saved_events(db, "contract_saved")[0]
    assert first["properties"]["origin"] == "clone"
    assert first["properties"]["is_first_contract"] is True

    store.delete_dataset(db, clone_id, user_id(db))
    edited_contract = {
        "name": "Converted contract",
        "columns": sample["contract"]["columns"],
    }
    store.update_dataset_contract(
        db, sample["id"], user_id(db), "Converted contract", edited_contract
    )
    converted = store.get_dataset(db, sample["id"])
    assert converted["is_sample"] is False
    saved = saved_events(db, "contract_saved")
    assert len(saved) == 2
    assert saved[-1]["properties"]["is_first_contract"] is False


def test_sample_creation_rolls_back_when_run_is_busy(
    authed_client, db, monkeypatch
):
    def busy(*args, **kwargs):
        raise engine.ValidationBusy("Validation is busy. Try again shortly.")

    monkeypatch.setattr(monitor, "execute_run", busy)
    response = authed_client.post("/datasets/sample")

    assert response.status_code == 429
    assert b"Validation is busy" in response.data
    assert store.list_datasets(db, user_id(db)) == []


def test_conservative_inference_rules():
    header = [
        "transaction_id",
        "transaction_date",
        "vendor",
        "amount",
        "status",
        "receipt_email",
    ]
    contract = onboarding.conservative_contract(
        "Bookkeeping", header, good_rows()
    )
    columns = {column["name"]: column for column in contract["columns"]}

    assert columns["transaction_id"]["type"] == "string"
    assert columns["transaction_id"]["required"] is True
    assert columns["transaction_id"]["unique"] is True
    assert columns["transaction_date"]["type"] == "date"
    assert columns["amount"]["type"] == "number"
    assert columns["amount"]["min"] is None
    assert columns["status"]["allowed"] == ["posted", "pending", "reconciled"]
    assert columns["vendor"]["allowed"] is None
    assert columns["receipt_email"]["type"] == "email"
    assert columns["receipt_email"]["required"] is False
    assert all(column["pattern"] is None for column in columns.values())
    assert all(column["max"] is None for column in columns.values())


def test_inference_needs_repeated_evidence():
    header = ["transaction_id", "amount", "status", "valid"]
    rows = [
        ["001", "10", "posted", "yes"],
        ["002", "20", "pending", "no"],
    ]
    contract = onboarding.conservative_contract("Small", header, rows)
    columns = {column["name"]: column for column in contract["columns"]}

    assert all(column["type"] == "string" for column in columns.values())
    assert all(column["required"] is False for column in columns.values())
    assert all(column["unique"] is False for column in columns.values())
    assert all(column["allowed"] is None for column in columns.values())


def test_inference_route_drafts_without_saving_then_saves_reviewed_contract(
    authed_client, db
):
    lines = [
        "transaction_id,transaction_date,vendor,amount,status,receipt_email"
    ]
    for row in good_rows():
        lines.append(",".join(row))

    draft = authed_client.post(
        "/datasets/new/infer",
        data={
            "inference_name": "Monthly bookkeeping",
            "inference_text": "\n".join(lines),
        },
    )

    assert draft.status_code == 200
    assert b"Draft contract to review" in draft.data
    assert b"Nothing has been saved yet" in draft.data
    assert b"Save reviewed contract" in draft.data
    assert b'value="inferred"' in draft.data
    assert store.list_datasets(db, user_id(db)) == []

    inferred = saved_events(db, "contract_draft_inferred")[0]
    assert inferred["properties"] == {
        "file_type": "csv",
        "row_bucket": "11-100",
        "column_count_bucket": "6-10",
    }
    assert "transaction_id" not in json.dumps(inferred)

    saved = authed_client.post(
        "/datasets/new",
        data={
            "contract_origin": "inferred",
            "dataset_name": "Monthly bookkeeping",
            "col_name": ["transaction_id", "amount", "status"],
            "col_type": ["string", "number", "string"],
            "col_required": ["yes", "yes", "yes"],
            "col_unique": ["yes", "no", "no"],
            "col_min": ["", "", ""],
            "col_max": ["", "", ""],
            "col_pattern": ["", "", ""],
            "col_allowed": ["", "", "posted, pending, reconciled"],
        },
        follow_redirects=False,
    )
    assert saved.status_code == 302
    assert len(store.list_datasets(db, user_id(db))) == 1
    contract_saved = saved_events(db, "contract_saved")[0]
    assert contract_saved["properties"]["origin"] == "inferred"
    assert contract_saved["properties"]["is_first_contract"] is True


def test_inference_upload_xlsx_and_authenticated_row_cap(authed_client, db):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["transaction_id", "amount", "status"])
    for index in range(2001):
        sheet.append([f"TXN-{index}", index + 0.5, "posted"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    response = authed_client.post(
        "/datasets/new/infer",
        data={
            "inference_name": "Workbook export",
            "inference_file": (io.BytesIO(buffer.getvalue()), "export.xlsx"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert b"Inferred from 2001 data rows" in response.data
    assert b"first sheet only" in response.data
    assert store.list_datasets(db, user_id(db)) == []
    inferred = saved_events(db, "contract_draft_inferred")[0]
    assert inferred["properties"]["file_type"] == "xlsx"
    assert inferred["properties"]["row_bucket"] == "1001-10000"


def test_inference_errors_and_quota_do_not_save(authed_client, db, monkeypatch):
    neither = authed_client.post(
        "/datasets/new/infer", data={"inference_text": ""}
    )
    assert neither.status_code == 400
    assert b"Upload one CSV, XLSX, JSON, or NDJSON file" in neither.data

    duplicate = authed_client.post(
        "/datasets/new/infer",
        data={
            "inference_text": "amount,Amount\n1,2\n3,4\n5,6\n",
        },
    )
    assert duplicate.status_code == 400
    assert b"Duplicate column names" in duplicate.data

    corrupt = authed_client.post(
        "/datasets/new/infer",
        data={
            "inference_file": (io.BytesIO(b"not a workbook"), "export.xlsx"),
        },
        content_type="multipart/form-data",
    )
    assert corrupt.status_code == 400
    assert b"not a valid XLSX workbook" in corrupt.data
    assert store.list_datasets(db, user_id(db)) == []

    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    store.create_dataset(
        db,
        user_id(db),
        "Existing",
        {"name": "Existing", "columns": [{"name": "amount"}]},
    )
    blocked = authed_client.post(
        "/datasets/new/infer",
        data={
            "inference_text": "amount\n1\n2\n3\n",
        },
    )
    assert blocked.status_code == 400
    assert b"Dataset limit reached" in blocked.data
    assert len(store.list_datasets(db, user_id(db))) == 1


def test_builder_error_preserves_reviewed_edits(authed_client):
    response = authed_client.post(
        "/datasets/new",
        data={
            "contract_origin": "inferred",
            "dataset_name": "Reviewed draft",
            "col_name": ["custom_amount", "custom_amount"],
            "col_type": ["number", "string"],
            "col_required": ["yes", "no"],
            "col_unique": ["no", "yes"],
            "col_min": ["0", ""],
            "col_max": ["", ""],
            "col_pattern": ["", ""],
            "col_allowed": ["", "posted, pending"],
        },
    )

    assert response.status_code == 200
    assert b"listed twice" in response.data
    # Both reviewed column rows survive; the name also appears in
    # cross-field rule column pickers, so count the inputs precisely.
    assert response.data.count(
        b'name="col_name" aria-label="Column '
    ) >= 2
    assert response.data.count(b'value="custom_amount"') >= 2
    assert b'value="posted, pending"' in response.data
    assert b'value="inferred"' in response.data
    assert b"orders" not in response.data


def test_empty_states_for_dataset_alerts_and_dashboard(authed_client, db):
    dataset_id = store.create_dataset(
        db,
        user_id(db),
        "Real contract",
        {"name": "Real contract", "columns": [{"name": "amount"}]},
    )

    dashboard = authed_client.get("/")
    assert b"No runs yet" in dashboard.data
    assert b"Run your first check" in dashboard.data
    assert b"No alerts yet" in dashboard.data
    assert b"Set alert rules" in dashboard.data

    dataset_page = authed_client.get(f"/datasets/{dataset_id}")
    assert b"No run history yet" in dataset_page.data
    assert b"Run the first delivery" in dataset_page.data

    alerts_page = authed_client.get("/alerts")
    assert b"No alerts yet" in alerts_page.data
    assert b"Set alert rules" in alerts_page.data


def test_measurement_report_counts_onboarding_events(authed_client, db):
    authed_client.post("/datasets/sample")
    authed_client.post(
        "/datasets/new/infer",
        data={
            "inference_text": "amount,status\n1,posted\n2,pending\n3,posted\n",
        },
    )

    with events.connect(db) as conn:
        report = events.report(conn)

    assert "sample datasets: 1" in report
    assert "inferred contract drafts: 1" in report
    assert "first contracts: 0" in report


def test_small_inference_explains_missing_rules(authed_client):
    response = authed_client.post(
        "/datasets/new/infer",
        data={"inference_text": "transaction_id,amount,status\n1,10,posted\n"},
    )

    assert response.status_code == 200
    assert b"fewer than 3 data rows" in response.data
    assert b"Identifier-like columns" in response.data


def test_sample_and_inference_rate_limits(authed_client, db):
    now = time.time()
    with authed_client.session_transaction() as session:
        session["sample_creation_times"] = [now] * 5
        session["inference_times"] = [now] * 20

    sample = authed_client.post("/datasets/sample")
    assert sample.status_code == 429
    assert b"created several times this hour" in sample.data
    assert store.list_datasets(db, user_id(db)) == []

    inference = authed_client.post(
        "/datasets/new/infer",
        data={"inference_text": "amount\n1\n2\n3\n"},
    )
    assert inference.status_code == 429
    assert b"inferred a lot of drafts this hour" in inference.data
    assert store.list_datasets(db, user_id(db)) == []


def test_privacy_describes_inference_and_sample(authed_client):
    page = authed_client.get("/privacy")

    assert b"rows are parsed in memory" in page.data
    assert b"fictional demo data" in page.data
    assert b"inferred contract drafts" in page.data
    assert b"do not count as contract saves" in page.data
