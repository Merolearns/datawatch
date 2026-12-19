"""First-run onboarding: sample dataset and contract-from-sample drafts.

Sample rows are fictional and labeled as a demo wherever they appear. A
contract inferred from a user's good file is only a draft for review: the
rows are parsed in memory, never stored, and nothing is saved until the
user confirms the reviewed contract in the builder.
"""

import os
import re
from collections import Counter

import checker
import engine
from onboarding_sample import (  # noqa: F401  (re-exported)
    SAMPLE_CONTRACT,
    SAMPLE_CSV,
    SAMPLE_DATASET_NAME,
    SAMPLE_FILENAME,
    _run_sample,
    _sample_lock,
    create_sample_dataset,
    find_sample_dataset,
    is_sample_dataset,
)


_IDENTITY_TOKEN = re.compile(
    r"(?:^|[^a-z0-9])(?:id|email|sku|code)(?:$|[^a-z0-9])"
)
_IDENTITY_CAMEL = re.compile(r"(?:Id|ID|Email|SKU|Code)$")


class InferenceError(ValueError):
    """A user-facing contract-from-sample problem."""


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
