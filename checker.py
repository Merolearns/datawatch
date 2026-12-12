"""Public front door: landing page, free anonymous checker, template pages.

Uploaded rows are never stored: the file is parsed and validated in memory,
and the downloads are built in the browser from the result page. Only when a
visitor chooses "save as recurring contract" is the contract (column names
and rules, no rows) stored, briefly, until they sign in or sign up.
"""

import collections
import csv
import datetime
import io
import json
import math
import os
import re
import secrets
import threading
import time
import zipfile
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import escape

import engine
import store

bp = Blueprint("checker", __name__)

MAX_ROWS = 2000
MAX_COLUMNS = 100
# Raw rows read, blank ones included, so a file of empty lines or an XLSX
# with a huge declared range cannot keep the parser busy.
MAX_SCANNED_ROWS = 10_000
# Cells in one raw row, checked before any per-cell conversion.
MAX_RAW_WIDTH = 1000
# Total characters kept across header and data cells. Matches the 5 MB upload
# cap, so any CSV that fits the upload fits here; it stops an XLSX whose
# shared strings repeat one long value from inflating the result page.
MAX_TEXT_CHARS = 5_000_000
XLSX_MAX_UNCOMPRESSED = 50 * 1024 * 1024
XLSX_MAX_ENTRIES = 1000
PENDING_TTL = 30 * 60  # seconds an anonymous saved contract waits for sign-up
PENDING_MAX_LIVE = 1000
SAVE_FIELD_MAX = 200_000  # characters in the posted contract JSON
TYPES = ("string", "integer", "number", "boolean", "date", "email")
DELIMITERS = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}


class CheckError(ValueError):
    pass


def _col(
    name,
    col_type="string",
    required=False,
    unique=False,
    min=None,
    pattern=None,
    allowed=None,
):
    return {
        "name": name,
        "type": col_type,
        "required": required,
        "unique": unique,
        "min": min,
        "max": None,
        "pattern": pattern,
        "allowed": allowed,
    }


TF = ["true", "false"]


def _shopify_checks(rows):
    """A row with a blank Title is a variant/image row and must carry the
    product's URL handle."""
    out = []
    for i, row in enumerate(rows, 1):
        if not row.get("Title", "").strip() and not row.get("URL handle", "").strip():
            out.append(
                _violation(
                    i,
                    "Title",
                    "shopify_title",
                    "Title is blank, so URL handle is needed to "
                    "attach this variant or image row to a product",
                    "",
                )
            )
    return out, len(rows)


def _num(value):
    try:
        return float(value)
    except ValueError:
        return None


def _journal_checks(rows):
    out = []
    checks = 0
    totals = {}  # Journal No. -> [first row, debits, credits]
    for i, row in enumerate(rows, 1):
        date = row.get("Journal Date", "").strip()
        if date:
            checks += 1
            ok = False
            for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
                try:
                    datetime.datetime.strptime(date, fmt)
                    ok = True
                except ValueError:
                    pass
            if not ok:
                out.append(
                    _violation(
                        i,
                        "Journal Date",
                        "journal_date",
                        "Journal Date must be yyyy-mm-dd or mm/dd/yyyy",
                        date,
                    )
                )

        debit, credit = row.get("Debits", "").strip(), row.get("Credits", "").strip()
        filled = [v for v in (debit, credit) if v]
        checks += 1
        if len(filled) != 1 or not ((_num(filled[0]) or 0) > 0):
            out.append(
                _violation(
                    i,
                    "Debits",
                    "journal_line",
                    "Each line needs exactly one of Debits or Credits, greater than 0",
                    f"{debit} / {credit}",
                )
            )

        account = row.get("Account Name", "").casefold()
        if "accounts payable" in account or "accounts receivable" in account:
            checks += 1
            if not row.get("Name", "").strip():
                out.append(
                    _violation(
                        i,
                        "Name",
                        "journal_name",
                        "Name is required on Accounts Payable and "
                        "Accounts Receivable lines",
                        "",
                    )
                )

        number = row.get("Journal No.", "").strip()
        if number:
            entry = totals.setdefault(number, [i, 0.0, 0.0])
            entry[1] += _num(debit) or 0.0
            entry[2] += _num(credit) or 0.0

    for number, (first, debits, credits) in totals.items():
        checks += 1
        if abs(debits - credits) > 0.005:
            out.append(
                _violation(
                    first,
                    "Journal No.",
                    "journal_balance",
                    f"Journal {number} is unbalanced: debits {debits:.2f}, "
                    f"credits {credits:.2f}",
                    number,
                )
            )
    return out, checks


TEMPLATES = {
    # https://help.shopify.com/en/manual/products/import-export/using-csv#csv-file-description
    "shopify-products": {
        "name": "Shopify product import",
        "vendor": "Shopify",
        "summary": "Check a Shopify product CSV before you import it.",
        "description": (
            "Validates the columns Shopify documents for product imports: URL "
            "handles with only letters, numbers, and dashes, prices and costs "
            "of 0 or more, whole-number inventory and weights, and the fixed "
            "values Shopify accepts for status, tax, inventory tracker, "
            "weight unit, and true/false fields. Rows with a blank Title are "
            "treated as variant or image rows and must carry a URL handle."
        ),
        "source": "https://help.shopify.com/en/manual/products/import-export/using-csv#csv-file-description",
        "must_have": {"Title"},
        "checks": _shopify_checks,
        "columns": [
            _col("Title"),
            _col("URL handle", pattern="[A-Za-z0-9-]+"),
            *[
                _col(n)
                for n in (
                    "Description",
                    "Vendor",
                    "Product category",
                    "Type",
                    "Tags",
                    "Collection",
                )
            ],
            _col("Published on online store", allowed=TF),
            # Shopify: when the Status column is present it needs a value.
            # Columns absent from the file are left out of the contract.
            _col("Status", required=True, allowed=["active", "draft", "archived"]),
            *[_col(f"Option{i} {k}") for i in (1, 2, 3) for k in ("name", "value")],
            _col("SKU"),
            _col("Barcodes"),
            *[
                _col(n, "number", min=0)
                for n in ("Price", "Compare-at price", "Cost per item")
            ],
            _col("Charge tax", allowed=TF),
            _col(
                "Inventory tracker",
                allowed=["shopify", "shipwire", "amazon_marketplace_web"],
            ),
            _col("Inventory quantity", "integer"),
            _col("Continue selling when out of stock", allowed=["deny", "continue"]),
            _col("Weight value (grams)", "integer", min=0),
            _col("Weight unit for display", allowed=["g", "kg", "lb", "oz"]),
            _col("Requires shipping", allowed=TF),
            _col("Fulfillment service"),
            *[
                _col(n)
                for n in (
                    "Product image URL",
                    "Variant image URL",
                    "Image alt text",
                    "SEO title",
                    "SEO description",
                )
            ],
            _col("Image position", "integer", min=1),
            _col("Gift card", allowed=TF),
        ],
    },
    # https://knowledge.hubspot.com/properties/hubspots-default-contact-properties
    # https://knowledge.hubspot.com/import-and-export/understand-the-import-tool
    # https://knowledge.hubspot.com/records/use-lifecycle-stages
    "hubspot-contacts": {
        "name": "HubSpot contacts import",
        "vendor": "HubSpot",
        "summary": "Check a HubSpot contacts CSV before you import it.",
        "description": (
            "Email is HubSpot's unique identifier for contacts, so every row "
            "needs a valid, non-duplicate email. Lifecycle stage and Lead "
            "status must use HubSpot's default values. Other default contact "
            "properties are accepted as text."
        ),
        "source": "https://knowledge.hubspot.com/import-and-export/understand-the-import-tool",
        "must_have": {"Email"},
        "checks": None,
        "columns": [
            _col("Email", "email", required=True, unique=True),
            *[
                _col(n)
                for n in (
                    "First name",
                    "Last name",
                    "Phone number",
                    "Company name",
                    "Job title",
                    "Website URL",
                    "City",
                    "State/Region",
                    "Country/Region",
                    "Postal code",
                    "Contact owner",
                )
            ],
            _col(
                "Lifecycle stage",
                allowed=[
                    "Subscriber",
                    "Lead",
                    "Marketing Qualified Lead",
                    "Sales Qualified Lead",
                    "Opportunity",
                    "Customer",
                    "Evangelist",
                    "Other",
                ],
            ),
            _col(
                "Lead status",
                allowed=[
                    "New",
                    "Open",
                    "In Progress",
                    "Open Deal",
                    "Unqualified",
                    "Attempted to Contact",
                    "Connected",
                    "Bad Timing",
                ],
            ),
        ],
    },
    # https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/import-journal-entries-quickbooks-online/L4tQBwbs7_US_en_US
    "quickbooks-journal": {
        "name": "QuickBooks Online journal import",
        "vendor": "QuickBooks Online",
        "summary": "Check a QuickBooks Online journal entry CSV before you import it.",
        "description": (
            "Checks the six journal import fields Intuit documents plus Name. "
            "Every line needs a journal number, a date (yyyy-mm-dd or "
            "mm/dd/yyyy), an account, and exactly one positive debit or "
            "credit. Each journal entry must balance, and lines posted to "
            "Accounts Payable or Accounts Receivable need a Name."
        ),
        "source": "https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/import-journal-entries-quickbooks-online/L4tQBwbs7_US_en_US",
        "must_have": {"Journal No.", "Journal Date", "Account Name"},
        "checks": _journal_checks,
        "row_note": (
            1000,
            "QuickBooks Online imports up to 1000 lines per file. "
            "Split this file before importing.",
        ),
        "columns": [
            _col("Journal No.", required=True),
            _col("Journal Date", required=True),
            _col("Account Name", required=True),
            _col("Journal/Description"),
            _col("Debits", "number", min=0),
            _col("Credits", "number", min=0),
            _col("Name"),
        ],
    },
}
TEMPLATE_PATTERNS = {
    c["pattern"] for t in TEMPLATES.values() for c in t["columns"] if c["pattern"]
}


def _violation(row, column, rule, message, value):
    return {
        "row": row,
        "column": column,
        "rule": rule,
        "severity": "error",
        "message": message,
        "value": value,
    }


# ---- parsing ----------------------------------------------------------------


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _table(raw_rows):
    """Header + padded data rows from an iterator of value lists, with caps."""
    header = None
    rows = []
    chars = 0
    for scanned, raw in enumerate(raw_rows, 1):
        if scanned > MAX_SCANNED_ROWS:
            raise CheckError(
                f"The free checker scans up to {MAX_SCANNED_ROWS} rows, "
                "blank rows included. Remove empty rows or split the file."
            )
        if len(raw) > MAX_RAW_WIDTH:
            raise CheckError(
                f"Row {scanned} of the file has {len(raw)} cells; the free "
                f"checker reads up to {MAX_RAW_WIDTH} per row."
            )
        values = [_cell(v) for v in raw]
        chars += sum(map(len, values))
        if chars > MAX_TEXT_CHARS:
            raise CheckError(
                f"The file holds more than {MAX_TEXT_CHARS:,} characters of "
                "cell text, which is more than the free checker reads."
            )
        if header is None:
            while values and not values[-1]:
                values.pop()
            if not values:
                continue
            if len(values) > MAX_COLUMNS:
                raise CheckError(
                    f"The free checker reads up to {MAX_COLUMNS} columns; "
                    f"this file has {len(values)}."
                )
            if "" in values:
                raise CheckError(f"Column {values.index('') + 1} has no header name.")
            folded = [v.casefold() for v in values]
            dupes = sorted({v for v in values if folded.count(v.casefold()) > 1})
            if dupes:
                raise CheckError(
                    f"Duplicate column names in the header: {', '.join(dupes)}."
                )
            header = values
            continue
        if not any(values):
            continue
        if len(rows) >= MAX_ROWS:
            raise CheckError(
                f"The free checker reads up to {MAX_ROWS} data rows. Sign up to "
                "check larger files on a recurring contract."
            )
        width = len(header)
        if any(values[width:]):
            last = max(i for i, v in enumerate(values) if v) + 1
            raise CheckError(
                f"Data row {len(rows) + 1} has {last} fields but the header "
                f"has {width}. Add header names for the extra values or "
                "remove them."
            )
        rows.append((values + [""] * width)[:width])
    if header is None:
        raise CheckError("That file is empty.")
    if not rows:
        raise CheckError("That file has a header but no data rows.")
    return header, rows


def read_csv(data):
    if b"\x00" in data[:4096]:
        raise CheckError("That file does not look like a text CSV.")
    try:
        text, encoding = data.decode("utf-8-sig"), "UTF-8"
    except UnicodeDecodeError:
        try:
            text, encoding = data.decode("cp1252"), "Windows-1252"
        except UnicodeDecodeError:
            raise CheckError(
                "Could not read the file's text encoding. "
                "Save it as UTF-8 CSV and try again."
            ) from None
    sample = text[:8192]
    try:
        delimiter = (
            csv.Sniffer().sniff(sample, delimiters="".join(DELIMITERS)).delimiter
        )
    except csv.Error:
        first = sample.splitlines()[0] if sample.strip() else ""
        delimiter = max(DELIMITERS, key=first.count) if first else ","
    try:
        header, rows = _table(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error as e:  # e.g. a field over the csv module's size limit
        raise CheckError(f"Could not parse the CSV: {e}.") from None
    return header, rows, f"Encoding {encoding}, {DELIMITERS[delimiter]}-delimited"


def _check_zip(data):
    """Decompress every entry with a real byte budget; declared sizes in the
    zip directory can lie."""
    too_big = CheckError("That workbook expands too large to check safely.")
    budget = XLSX_MAX_UNCOMPRESSED
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > XLSX_MAX_ENTRIES:
                raise too_big
            for info in infos:
                with zf.open(info) as f:
                    while chunk := f.read(min(1 << 20, budget + 1)):
                        budget -= len(chunk)
                        if budget < 0:
                            raise too_big
    except CheckError:
        raise
    except Exception:  # noqa: BLE001 - bad CRC, encryption, odd compression
        raise CheckError("That file is not a valid XLSX workbook.") from None


def read_xlsx(data):
    import openpyxl  # only needed for XLSX uploads

    _check_zip(data)
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - any parser failure is a bad upload
        raise CheckError("That file is not a valid XLSX workbook.") from None
    try:
        ws = wb.worksheets[0]
        # Read-only iteration pads every row to the declared range and drops
        # cells outside it. Ignore the declaration so rows follow the real
        # cells: a crafted range cannot inflate them, a short one cannot hide
        # extra values, and _table's row and width caps bound the rest.
        ws.reset_dimensions()
        header, rows = _table(ws.iter_rows(values_only=True))
        return header, rows, f'Sheet "{ws.title}" (first sheet only)'
    except CheckError:
        raise
    except Exception:  # noqa: BLE001 - malformed sheet XML surfaces during iteration
        raise CheckError("That file is not a valid XLSX workbook.") from None
    finally:
        wb.close()


def read_upload(filename, data):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".csv":
        if data[:2] == b"PK":
            raise CheckError("That file is a zip archive, not a CSV.")
        return read_csv(data)
    if ext == ".xlsx":
        if data[:2] != b"PK":
            raise CheckError("That file is not a valid XLSX workbook.")
        return read_xlsx(data)
    raise CheckError(
        "Upload a .csv or .xlsx file. Other formats (including .xls "
        "and .xlsm) are not accepted."
    )


# ---- contracts and checks -----------------------------------------------------


def infer_contract(name, header, rows):
    columns = []
    for idx, col in enumerate(header):
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        col_type = next(
            (
                t
                for t in ("integer", "number", "date", "email", "boolean")
                if filled and all(engine._type_is_valid(v, t) for v in filled)
            ),
            "string",
        )
        identity = any(h in col.casefold() for h in ("id", "email", "sku", "code"))
        columns.append(
            _col(
                col,
                col_type,
                required=bool(values) and len(filled) == len(values),
                unique=identity and bool(filled) and len(set(filled)) == len(filled),
            )
        )
    return {"name": name, "columns": columns}


def run_check(template_slug, filename, header, rows):
    info = []
    if template_slug in TEMPLATES:
        tpl = TEMPLATES[template_slug]
        by_fold = {c["name"].casefold(): c["name"] for c in tpl["columns"]}
        mapping = {
            i: by_fold[h.casefold()]
            for i, h in enumerate(header)
            if h.casefold() in by_fold
        }
        present = set(mapping.values())
        contract = {
            "name": tpl["name"],
            "columns": [
                dict(c)
                for c in tpl["columns"]
                if c["name"] in present or c["name"] in tpl["must_have"]
            ],
        }
        keyed = [{mapping[i]: v for i, v in enumerate(r) if i in mapping} for r in rows]
        absent = [c["name"] for c in tpl["columns"] if c["name"] not in present]
        extra = [h for i, h in enumerate(header) if i not in mapping]
        if absent:
            info.append("Template columns not in this file: " + ", ".join(absent))
        if extra:
            info.append("File columns the template does not check: " + ", ".join(extra))
        limit, note = tpl.get("row_note", (None, None))
        if limit and len(rows) > limit:
            info.append(note)
    else:
        stem = os.path.splitext(os.path.basename(filename or ""))[0][:100]
        contract = infer_contract(stem or "Inferred contract", header, rows)
        keyed = [dict(zip(header, r)) for r in rows]

    result = engine.validate(keyed, contract)
    checks = TEMPLATES.get(template_slug, {}).get("checks")
    if checks and keyed and keyed[0]:
        # Custom checks count exactly like engine checks: their violations
        # join the list and their check count joins checks_run, then the
        # score is recomputed with the engine's own formula.
        extra_violations, extra_checks = checks(keyed)
        result["violations"].extend(extra_violations)
        result["violations"].sort(key=lambda v: v["row"] or 0)
        result["checks_run"] += extra_checks
        errors = len(result["violations"])
        result["summary"]["errors"] = errors
        result["passed"] = errors == 0
        result["score"] = max(
            0.0, round(100 * (1 - errors / max(1, result["checks_run"])), 1)
        )
    return contract, result, info


# ---- pending contract ("save as recurring contract") ---------------------------


def _compact(contract):
    # Keep only set keys so the save form's hidden field stays small.
    return {
        "name": contract["name"],
        "columns": [
            {k: v for k, v in c.items() if v not in (None, False)}
            for c in contract["columns"]
        ],
    }


def sanitize_contract(raw):
    """Rebuild a contract from untrusted input using whitelisted keys only."""
    if not isinstance(raw, dict) or not isinstance(raw.get("columns"), list):
        return None
    columns, seen = [], set()
    for c in raw["columns"][:MAX_COLUMNS]:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name", "")).strip()[:100]
        if not name or name in seen:
            continue
        seen.add(name)
        allowed = c.get("allowed")
        minv = c.get("min")
        columns.append(
            {
                "name": name,
                "type": c.get("type") if c.get("type") in TYPES else "string",
                "required": c.get("required") is True,
                "unique": c.get("unique") is True,
                "min": float(minv)
                if isinstance(minv, (int, float))
                and not isinstance(minv, bool)
                and math.isfinite(minv)
                else None,
                "max": None,
                "pattern": c.get("pattern")
                if c.get("pattern") in TEMPLATE_PATTERNS
                else None,
                "allowed": [str(a)[:200] for a in allowed[:100]]
                if isinstance(allowed, list) and allowed
                else None,
            }
        )
    if not columns:
        return None
    return {
        "name": str(raw.get("name") or "").strip()[:100] or "Checked file",
        "columns": columns,
    }


def claim_pending_contract(db_path, user_id):
    """After login/register: turn a pending contract into a dataset.
    Returns the dataset URL, or None when there is nothing pending.

    The session cookie carries only a random token; the contract waits in
    the database, is deleted on claim, and is ignored once expired."""
    token = session.pop("pending_contract_token", None)
    if not isinstance(token, str):
        return None
    contract = sanitize_contract(
        store.take_pending_contract(db_path, token, time.time())
    )
    if contract is None:
        return None
    return _create_dataset(db_path, user_id, contract)


def _create_dataset(db_path, user_id, contract):
    dataset_id = store.create_dataset(db_path, user_id, contract["name"], contract)
    return url_for("dataset_detail", dataset_id=dataset_id)


# ---- routes -------------------------------------------------------------------


def _form_page(template_name, slug=None, error=None, status=200):
    tpl = TEMPLATES.get(slug)
    return render_template(
        template_name,
        templates=TEMPLATES,
        slug=slug,
        tpl=tpl,
        error=error,
        max_rows=MAX_ROWS,
    ), status


def landing():
    return _form_page("landing.html")


def _rate_limited():
    # Throttle per session cookie. The app does not trust client IP headers
    # (no proxy-fix config), and clearing cookies bypasses this limit, so it
    # only slows one well-behaved visitor. The process-wide gate (_admit:
    # concurrency plus CHECKER_GLOBAL_HOURLY) is what bounds total volume,
    # alongside the size, row, and column caps.
    limit = current_app.config.get("CHECKER_RATE_LIMIT", 20)
    now = time.time()
    recent = [t for t in session.get("check_times", []) if now - t < 3600]
    if len(recent) >= limit:
        session["check_times"] = recent
        return True
    session["check_times"] = recent + [now]
    return False


_gate_lock = threading.Lock()


def _gate():
    # Process-wide state for POST /check. Production runs one gunicorn worker
    # with several threads, so per-app state plus a lock covers every request.
    return current_app.extensions.setdefault(
        "checker_gate", {"active": 0, "times": collections.deque()}
    )


def _admit():
    """Nonblocking: take a check slot, or return the reason there is none.
    CHECKER_MAX_CONCURRENT leaves the other threads free for the dashboard;
    CHECKER_GLOBAL_HOURLY caps admitted checks across all visitors."""
    max_active = current_app.config.get("CHECKER_MAX_CONCURRENT", 2)
    hourly = current_app.config.get("CHECKER_GLOBAL_HOURLY", 600)
    now = time.monotonic()
    with _gate_lock:
        gate = _gate()
        times = gate["times"]
        while times and now - times[0] >= 3600:
            times.popleft()
        if len(times) >= hourly:
            return (
                "The free checker has reached its hourly limit. Please try again later."
            )
        if gate["active"] >= max_active:
            return "The checker is busy right now. Please try again in a moment."
        gate["active"] += 1
        times.append(now)
    return None


def _release():
    with _gate_lock:
        _gate()["active"] -= 1


@bp.after_request
def _no_store(resp):
    # Check results echo the visitor's rows; keep them out of every cache.
    if request.method == "POST" and request.endpoint == "checker.check":
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Pragma"] = "no-cache"
    return resp


@bp.route("/check", methods=["GET", "POST"])
def check():
    if request.method == "GET":
        return _form_page("check.html")
    slug = request.form.get("template", "infer")
    slug = slug if slug in TEMPLATES else None
    page = "check.html"
    if _rate_limited():
        return _form_page(
            page,
            slug,
            "You have run a lot of checks this hour. "
            "Please wait a while and try again.",
            429,
        )
    busy = _admit()
    if busy:
        return _form_page(page, slug, busy, 429)
    try:
        return _check_upload(page, slug)
    finally:
        _release()


def _check_upload(page, slug):
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return _form_page(page, slug, "Choose a CSV or XLSX file to check.", 400)
    try:
        header, rows, source_info = read_upload(upload.filename, upload.read())
    except CheckError as e:
        return _form_page(page, slug, str(e), 400)

    contract, result, info = run_check(slug, upload.filename, header, rows)
    bad = sorted({v["row"] for v in result["violations"] if v["row"]})
    payload = {
        "header": header,
        "rows": rows,
        "bad": bad,
        "violations": [
            [v["row"] or "", v["column"], v["rule"], v["message"], v["value"] or ""]
            for v in result["violations"]
        ],
    }
    return render_template(
        "check_result.html",
        templates=TEMPLATES,
        tpl=TEMPLATES.get(slug),
        filename=upload.filename,
        result=result,
        contract=contract,
        save_json=json.dumps(_compact(contract)),
        info=info,
        source_info=source_info,
        payload=payload,
        bad_count=len(bad),
        shown=result["violations"][:200],
    )


@bp.route("/check/<slug>")
def template_page(slug):
    if slug not in TEMPLATES:
        abort(404)
    return _form_page("check.html", slug)


@bp.route("/check/save", methods=["POST"])
def save():
    # The checked contract comes back in the form, not the session cookie, so
    # a 100-column contract cannot overflow the cookie. It is untrusted input:
    # sanitize_contract keeps whitelisted keys, types, and patterns only.
    raw = request.form.get("contract", "")
    try:
        contract = (
            sanitize_contract(json.loads(raw)) if len(raw) <= SAVE_FIELD_MAX else None
        )
    except (ValueError, RecursionError):  # bad or deeply nested JSON
        contract = None
    if contract is None:
        return redirect(url_for("checker.check"))
    db_path = current_app.config["DB_PATH"]
    if session.get("user_id"):
        return redirect(_create_dataset(db_path, session["user_id"], contract))
    old = session.pop("pending_contract_token", None)
    if isinstance(old, str):
        store.take_pending_contract(db_path, old, time.time())
    token = secrets.token_urlsafe(32)
    now = time.time()
    if not store.add_pending_contract(
        db_path, token, _compact(contract), now + PENDING_TTL, now, PENDING_MAX_LIVE
    ):
        return _form_page(
            "check.html",
            error="Too many contracts are waiting to be saved right now. "
            "Create an account first, then check and save the file again.",
            status=429,
        )
    session["pending_contract_token"] = token
    return redirect(url_for("register"))


_DEFAULT_PUBLIC_HOSTS = "datawatch.40.160.149.104.nip.io,localhost,127.0.0.1"
_PUBLIC_HOSTNAME = r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.?"


def public_base():
    """Canonical origin for public URLs, without a trailing slash.

    Caddy terminates TLS, so request.url_root says http. Forwarded headers
    are deliberately not trusted. DATAWATCH_BASE_URL (for example
    https://datawatch.example) wins when it is a valid http(s) origin;
    otherwise use DATAWATCH_URL_SCHEME (default https) and an allowlisted host.
    """
    base = os.environ.get("DATAWATCH_BASE_URL", "").strip().rstrip("/")
    if base:
        try:
            parts = urlsplit(base)
            if (
                parts.scheme in ("http", "https")
                and parts.hostname
                and parts.username is None
                and not (parts.path or parts.query or parts.fragment)
                and not any(char.isspace() or ord(char) < 32 for char in base)
                and "\\" not in parts.netloc
                and (parts.port is None or parts.port > 0)
            ):
                return base
        except ValueError:
            pass
        current_app.logger.warning("event=invalid_base_url")
    scheme = os.environ.get("DATAWATCH_URL_SCHEME", "https").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "https"
    configured = os.environ.get("DATAWATCH_ALLOWED_HOSTS", _DEFAULT_PUBLIC_HOSTS)
    allowed = [
        host for entry in configured.split(",")
        if re.fullmatch(_PUBLIC_HOSTNAME, host := entry.strip().lower())
    ] or _DEFAULT_PUBLIC_HOSTS.split(",")
    host = request.headers.get("Host") or request.host
    hostname, separator, port = host.lower().partition(":")
    valid_port = not separator or (
        re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) <= 65535
    )
    if hostname in allowed and valid_port:
        return f"{scheme}://{host}"
    fallback = next(
        (host for host in allowed if host.rstrip(".") not in ("localhost", "127.0.0.1")),
        allowed[0],
    )
    return f"{scheme}://{fallback}"


@bp.app_context_processor
def _public_base_context():
    return {"public_base": public_base}


def _public_urls():
    root = public_base()
    return [
        root + p
        for p in (
            "/",
            "/check",
            *(f"/check/{s}" for s in TEMPLATES),
            "/privacy",
            "/terms",
        )
    ]


@bp.route("/robots.txt")
def robots():
    body = f"User-agent: *\nAllow: /\nSitemap: {public_base()}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@bp.route("/sitemap.xml")
def sitemap():
    urls = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in _public_urls())
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'
    )
    return Response(body, mimetype="application/xml")
