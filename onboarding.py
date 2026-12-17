"""First-run onboarding: sample dataset and contract-from-sample drafts.

Sample rows are fictional and labeled as a demo wherever they appear. A
contract inferred from a user's good file is only a draft for review: the
rows are parsed in memory, never stored, and nothing is saved until the
user confirms the reviewed contract in the builder.
"""

import os
import re
import threading
from collections import Counter

import checker
import engine
import monitor
import store


SAMPLE_DATASET_NAME = "Sample bookkeeping file (demo)"
SAMPLE_FILENAME = "sample-bookkeeping-demo.csv"
SAMPLE_CONTRACT = {
    "name": SAMPLE_DATASET_NAME,
    "sample": True,
    "columns": [
        {
            "name": "transaction_id",
            "type": "string",
            "required": True,
            "unique": True,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "transaction_date",
            "type": "date",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "vendor",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "account_code",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": ["6100", "6200", "6300", "6400"],
        },
        {
            "name": "amount",
            "type": "number",
            "required": True,
            "unique": False,
            "min": 0,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "tax_amount",
            "type": "number",
            "required": True,
            "unique": False,
            "min": 0,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "status",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": ["posted", "pending", "reconciled"],
        },
        {
            "name": "receipt_email",
            "type": "email",
            "required": False,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
    ],
}

# Fictional demo data only. The deliberate mistakes exercise required,
# type, range, allowed-value, and uniqueness checks in one short run.
SAMPLE_CSV = """transaction_id,transaction_date,vendor,account_code,amount,tax_amount,status,receipt_email
TXN-1001,2026-01-03,Sample Office Supply Co,6100,128.40,10.12,posted,receipts@example.com
TXN-1002,2026-01-04,Example Software LLC,6200,249.00,0.00,reconciled,billing@example.com
TXN-1003,2026-01-05,Demo Travel Services,6300,412.75,33.02,pending,travel@example.com
TXN-1004,2026-02-30,Sample Office Supply Co,6100,64.20,5.14,posted,receipts@example.com
TXN-1005,2026-01-07,,6200,89.99,7.20,posted,billing@example.com
TXN-1006,2026-01-08,Example Catering Co,9999,156.00,12.48,posted,events@example.com
TXN-1007,2026-01-09,Demo Travel Services,6300,-42.00,0.00,pending,travel@example.com
TXN-1008,2026-01-10,Example Software LLC,6200,199.00,15.92,paid,billing@example.com
TXN-1009,2026-01-11,Sample Office Supply Co,6100,73.25,5.86,posted,not-an-email
TXN-1001,2026-01-12,Example Catering Co,6400,210.50,16.84,reconciled,events@example.com
,2026-01-13,Demo Travel Services,6300,98.10,7.85,pending,travel@example.com
TXN-1012,2026-01-14,Example Software LLC,6200,"1,250.00",100.00,posted,billing@example.com
"""

_sample_lock = threading.Lock()
_IDENTITY_TOKEN = re.compile(
    r"(?:^|[^a-z0-9])(?:id|email|sku|code)(?:$|[^a-z0-9])"
)
_IDENTITY_CAMEL = re.compile(r"(?:Id|ID|Email|SKU|Code)$")


class InferenceError(ValueError):
    """A user-facing contract-from-sample problem."""


def is_sample_dataset(dataset):
    return bool(
        dataset
        and isinstance(dataset.get("contract"), dict)
        and dataset["contract"].get("sample") is True
    )


def find_sample_dataset(db_path, user_id):
    for summary in store.list_datasets(db_path, user_id):
        if summary.get("is_sample"):
            return store.get_dataset(db_path, summary["id"])
    return None


def _run_sample(db_path, dataset):
    store.set_alert_rules(db_path, dataset["id"], None, 0)
    return monitor.execute_run(
        db_path,
        dataset,
        SAMPLE_CSV,
        SAMPLE_FILENAME,
        source="sample",
        require_data_rows=True,
    )


def create_sample_dataset(db_path, user_id):
    """Create the labeled sample, its first run, and an alert rule.

    Returns (dataset_id, run_id, created, result). Repeating the action
    returns the existing sample instead of creating duplicates. The lock
    is process-local, matching the single-worker production shape.
    """
    with _sample_lock:
        existing = find_sample_dataset(db_path, user_id)
        if existing is not None:
            runs = store.list_runs(db_path, existing["id"], limit=1)
            if runs:
                return existing["id"], runs[0]["id"], False, None
            run_id, result = _run_sample(db_path, existing)
            return existing["id"], run_id, False, result

        # Check the run quota before creating anything, so a blocked
        # account does not get a half-finished sample dataset.
        store.check_run_quota(db_path, user_id)
        dataset_id = store.create_dataset(
            db_path, user_id, SAMPLE_DATASET_NAME, SAMPLE_CONTRACT
        )
        try:
            dataset = store.get_dataset(db_path, dataset_id)
            run_id, result = _run_sample(db_path, dataset)
        except Exception:  # noqa: BLE001 - deliberate: cleanup then re-raise
            store.delete_dataset(db_path, dataset_id, user_id)
            raise
        return dataset_id, run_id, True, result


def _identity_like(name):
    return bool(_IDENTITY_TOKEN.search(name.casefold()) or _IDENTITY_CAMEL.search(name))


def _clean_dataset_name(raw_name, fallback):
    name = (raw_name or "").strip()
    if len(name) > engine.MAX_NAME:
        raise InferenceError(
            f"Dataset name can have up to {engine.MAX_NAME} characters."
        )
    return name or fallback[:engine.MAX_NAME]


def conservative_contract(name, header, rows):
    """Infer a reviewable draft, tightening checker inference for saving.

    Types, required, and uniqueness need repeated evidence. Allowed
    values need a repeated low-cardinality string column. Patterns and
    ranges are never invented from a sample.
    """
    for column_name in header:
        if len(column_name) > engine.MAX_COLUMN_NAME:
            raise InferenceError(
                f"Column name {column_name[:40]!r} is longer than "
                f"{engine.MAX_COLUMN_NAME} characters. Rename that header "
                "in the file, then try again."
            )

    contract = checker.infer_contract(name, header, rows)
    for index, column in enumerate(contract["columns"]):
        values = [row[index] for row in rows]
        filled = [value for value in values if value]
        identity = _identity_like(column["name"])

        if len(filled) < 3:
            column["type"] = "string"
        elif identity and column["type"] != "email":
            # IDs and codes are identifiers, not quantities. Keeping
            # them as strings preserves leading zeroes and future
            # alphanumeric values.
            column["type"] = "string"

        column["required"] = len(rows) >= 3 and len(filled) == len(rows)
        column["unique"] = bool(
            identity
            and len(filled) >= 5
            and len(set(filled)) == len(filled)
        )
        column["min"] = None
        column["max"] = None
        column["pattern"] = None
        column["allowed"] = None

        if column["type"] == "string" and not identity and len(filled) >= 20:
            counts = Counter(filled)
            distinct = list(dict.fromkeys(filled))
            if (
                2 <= len(distinct) <= 8
                and min(counts.values()) >= 3
                and len(distinct) / len(filled) <= 0.4
                and all(
                    len(value) <= 50 and "," not in value and "\n" not in value
                    for value in distinct
                )
            ):
                column["allowed"] = distinct

    try:
        engine.validate_contract(contract, name=name, check_patterns=True)
    except ValueError as exc:
        raise InferenceError(str(exc)) from None
    return contract


def _draft(contract, header, rows, source_info, file_type):
    columns = contract["columns"]
    return contract, {
        "rows": len(rows),
        "columns": len(header),
        "source_info": source_info,
        "file_type": file_type,
        "typed_columns": sum(column["type"] != "string" for column in columns),
        "required_columns": sum(bool(column["required"]) for column in columns),
        "unique_columns": sum(bool(column["unique"]) for column in columns),
        "allowed_columns": sum(bool(column["allowed"]) for column in columns),
    }


@engine.validation_job
def infer_from_upload(filename, data, dataset_name=None):
    """Parse an authenticated CSV/XLSX/JSON sample and infer a draft."""
    if engine.is_xlsx_bytes(data):
        header, rows, source_info = checker.read_xlsx(data, authenticated=True)
        file_type = "xlsx"
    elif (filename or "").lower().endswith(".xlsx"):
        raise InferenceError("That file is not a valid XLSX workbook.")
    elif (filename or "").lower().endswith(".csv"):
        header, rows, source_info = checker.read_csv(data, authenticated=True)
        file_type = "csv"
    elif engine.sniff_json_kind(data) is not None:
        header, rows, source_info = checker.read_json(data, authenticated=True)
        file_type = "json"
    elif (filename or "").lower().endswith((".json", ".ndjson")):
        raise InferenceError(
            "That file is not valid JSON. Upload a JSON array of "
            "objects or NDJSON (one object per line)."
        )
    else:
        header, rows, source_info = checker.read_csv(data, authenticated=True)
        file_type = "csv"

    stem = os.path.splitext(os.path.basename(filename or ""))[0].strip()
    name = _clean_dataset_name(dataset_name, stem or "Inferred contract")
    contract = conservative_contract(name, header, rows)
    return _draft(contract, header, rows, source_info, file_type)


@engine.validation_job
def infer_from_paste(text, dataset_name=None):
    """Parse pasted CSV or JSON text and infer a draft contract."""
    if len(text) > engine.MAX_TEXT:
        raise InferenceError(
            f"Pasted text can have up to {engine.MAX_TEXT:,} characters."
        )
    data = text.encode("utf-8")
    if engine.sniff_json_kind(data) is not None:
        header, rows, source_info = checker.read_json(data, authenticated=True)
        file_type = "json"
    else:
        header, rows, source_info = checker.read_csv(data, authenticated=True)
        file_type = "csv"
    name = _clean_dataset_name(dataset_name, "Pasted sample")
    contract = conservative_contract(name, header, rows)
    return _draft(contract, header, rows, source_info, file_type)
