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

import changelog
import engine
import examples as _examples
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
XLSX_MAX_UNCOMPRESSED = engine.XLSX_MAX_UNCOMPRESSED
XLSX_MAX_ENTRIES = engine.XLSX_MAX_ENTRIES
PENDING_TTL = 30 * 60  # seconds an anonymous saved contract waits for sign-up
PENDING_MAX_LIVE = 1000
SAVE_FIELD_MAX = 200_000  # characters in the posted contract JSON
TYPES = ("string", "integer", "number", "boolean", "date", "email")
DELIMITERS = engine.DELIMITERS


class CheckError(ValueError):
    pass


from checker_templates import (  # noqa: F401  (re-exported)
    _col,
    TF,
    _violation,
    _shopify_checks,
    _num,
    _journal_checks,
    _full_name_check,
    _mailchimp_checks,
    _WOO_TYPES,
    _woocommerce_checks,
    _xero_checks,
    _parses,
    _qbo_name_check,
    _netsuite_checks,
    _KLAVIYO_CONSENT,
    _klaviyo_checks,
    _square_checks,
    _gusto_checks,
    TEMPLATES,
)
TEMPLATE_VARIANTS = ("full", "required")

# Example contracts (examples.py): fictional recurring files with no
# vendor standard. They share the template shape so the checker,
# save flow, and builder serve both, but they are not vendor
# templates and never take part in template suggestion.
EXAMPLES = _examples.EXAMPLES


def template_required_columns(slug):
    """Copies of the columns the vendor requires, in template order.

    A column counts as required when the template marks it must-have
    (the column has to be present in the file) or required on every
    row. Returns None for an unknown slug and an empty list when the
    vendor requires no single column (Klaviyo accepts any one
    identifier column, so there is no honest required-only set).
    """
    tpl = TEMPLATES.get(slug)
    if tpl is None:
        return None
    must_have = tpl.get("must_have") or set()
    return [
        dict(column)
        for column in tpl["columns"]
        if column["name"] in must_have or column.get("required")
    ]


def template_contract(slug, variant="full"):
    """A fresh copy of a template's column contract, or None.

    This is the column-rule contract only. A template's cross-row checks
    (journal balance, variant rows, and similar vendor rules) run in the
    free checker and are not part of a saved recurring contract.

    variant="full" keeps every documented column. variant="required"
    keeps only the columns the vendor requires (see
    template_required_columns), so a first run does not flood
    missing-column errors for optional columns the delivery never
    includes; optional columns can be added later by editing. The
    required variant returns None when the vendor requires no single
    column, so callers never save an empty contract.
    """
    tpl = TEMPLATES.get(slug)
    if tpl is None:
        return None
    if variant == "required":
        columns = template_required_columns(slug)
        if not columns:
            return None
    elif variant == "full":
        columns = [dict(column) for column in tpl["columns"]]
    else:
        return None
    return {
        "name": tpl["name"],
        "columns": columns,
    }


def example_contract(slug):
    """A fresh copy of an example's full column contract, or None."""
    ex = EXAMPLES.get(slug)
    if ex is None:
        return None
    # The saved dataset keeps the example label so nobody later
    # mistakes the invented rules for an agreed standard.
    contract = {
        "name": ex["name"] + " (example)",
        "columns": [dict(c) for c in ex["columns"]],
    }
    if ex.get("cross_rules"):
        contract["cross_rules"] = [dict(r) for r in ex["cross_rules"]]
    return contract


def _entry(slug):
    """The template or example behind a checker slug, or None."""
    return TEMPLATES.get(slug) or EXAMPLES.get(slug)


# Klaviyo has no single must-have column: any one identifier column will
# do, matching the template's own import rule.
_SUGGESTION_IDENTIFIERS = {
    "klaviyo-list": {"email", "email address", "phone number", "external id"},
}
_SUGGESTION_MIN_MATCHED = 4
_SUGGESTION_MIN_FILE_COVERAGE = 0.6


def suggest_template(header):
    """Suggest a vendor template from file headers, or return None.

    Conservative, headers only, exact case-insensitive name matches (the
    same matching the template check itself uses). A template is
    suggested only when all of these hold:

    - every must-have column is present (Klaviyo: at least one
      identifier column instead),
    - at least 4 headers match the template,
    - at least 60% of the file's headers match the template, so most of
      the file is explained by it,
    - the match is distinctive: at least one matched column belongs to
      no other template, or the template matches at least 2 more
      headers than every other template.

    Generic contact files (email, first name, last name, phone) match
    several templates equally and get no suggestion. Returns
    (slug, matched_count, header_count).
    """
    headers = {
        h.strip().strip("\ufeff").strip().casefold()
        for h in header
        if h and h.strip().strip("\ufeff").strip()
    }
    if len(headers) < _SUGGESTION_MIN_MATCHED:
        return None
    column_owners = collections.Counter()
    for tpl in TEMPLATES.values():
        for column in tpl["columns"]:
            column_owners[column["name"].casefold()] += 1
    scored = []
    for slug, tpl in TEMPLATES.items():
        names = {c["name"].casefold() for c in tpl["columns"]}
        matched = headers & names
        must_have = {name.casefold() for name in tpl["must_have"]}
        identifiers = _SUGGESTION_IDENTIFIERS.get(slug)
        must_ok = (
            bool(headers & identifiers)
            if identifiers
            else must_have <= headers
        )
        distinctive = sum(
            1 for name in matched if column_owners[name] == 1
        )
        scored.append((slug, len(matched), distinctive, must_ok))
    scored.sort(key=lambda item: (item[1], item[2]), reverse=True)
    slug, matched, distinctive, must_ok = scored[0]
    second_matched = scored[1][1] if len(scored) > 1 else 0
    if not must_ok or matched < _SUGGESTION_MIN_MATCHED:
        return None
    if matched / len(headers) < _SUGGESTION_MIN_FILE_COVERAGE:
        return None
    if distinctive < 1 and matched - second_matched < 2:
        return None
    if matched == second_matched and distinctive <= scored[1][2]:
        return None
    return slug, matched, len(headers)


TEMPLATE_PATTERNS = {
    c["pattern"]
    for t in (*TEMPLATES.values(), *EXAMPLES.values())
    for c in t["columns"]
    if c["pattern"]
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


def _table(raw_rows, authenticated=False):
    """Header + padded data rows from an iterator of value lists, with caps.

    The public checker keeps its smaller caps. Authenticated contract
    inference uses the same caps as authenticated runs, including the
    total-cell ceiling, so a large good file can still become a draft.
    """
    max_rows = engine.MAX_ROWS if authenticated else MAX_ROWS
    max_scanned_rows = engine.MAX_SCANNED_ROWS if authenticated else MAX_SCANNED_ROWS
    max_columns = engine.MAX_COLUMNS if authenticated else MAX_COLUMNS
    max_text_chars = engine.MAX_TEXT if authenticated else MAX_TEXT_CHARS
    max_cells = engine.MAX_CELLS if authenticated else None
    header = None
    rows = []
    chars = 0
    cells = 0
    for scanned, raw in enumerate(raw_rows, 1):
        if scanned > max_scanned_rows:
            if authenticated:
                raise CheckError(
                    f"This file has more than {max_scanned_rows:,} scanned "
                    "rows, blank rows included. Remove empty rows or split "
                    "the file."
                )
            raise CheckError(
                f"The free checker scans up to {MAX_SCANNED_ROWS} rows, "
                "blank rows included. Remove empty rows or split the file."
            )
        if len(raw) > MAX_RAW_WIDTH:
            if authenticated:
                raise CheckError(
                    f"Row {scanned} of the file has {len(raw)} cells; "
                    f"DataWatch reads up to {MAX_RAW_WIDTH:,} per row."
                )
            raise CheckError(
                f"Row {scanned} of the file has {len(raw)} cells; the free "
                f"checker reads up to {MAX_RAW_WIDTH} per row."
            )
        values = [_cell(v) for v in raw]
        if any(len(value) > engine.MAX_CELL for value in values):
            raise CheckError(f"A cell can have up to {engine.MAX_CELL:,} characters.")
        chars += sum(map(len, values))
        if chars > max_text_chars:
            if authenticated:
                raise CheckError(
                    f"The file holds more than {max_text_chars:,} characters "
                    "of cell text, which is more than DataWatch reads."
                )
            raise CheckError(
                f"The file holds more than {MAX_TEXT_CHARS:,} characters of "
                "cell text, which is more than the free checker reads."
            )
        if header is None:
            while values and not values[-1]:
                values.pop()
            if not values:
                continue
            if len(values) > max_columns:
                if authenticated:
                    raise CheckError(
                        f"A contract can have up to {max_columns} columns; "
                        f"this file has {len(values)}."
                    )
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
        if len(rows) >= max_rows:
            if authenticated:
                raise CheckError(
                    f"This file has more than {max_rows:,} data rows. "
                    "Split it into smaller files, then try again."
                )
            raise CheckError(
                f"The free checker reads up to {MAX_ROWS} data rows. Sign up to "
                "check larger files on a recurring contract."
            )
        width = len(header)
        cells += width
        if max_cells is not None and cells > max_cells:
            raise CheckError(
                f"This file has more than {max_cells:,} cells, including "
                "missing fields. Split it into smaller files, then try again."
            )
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


def read_csv(data, authenticated=False, delimiter=None):
    # Shared decode with the authenticated paths: UTF-16 and UTF-8
    # BOMs, strict UTF-8, Windows-1252 fallback, binary refused.
    try:
        text, encoding = engine.decode_text_bytes(data)
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    if delimiter is None:
        delimiter = engine.sniff_delimiter(text)
    try:
        header, rows = _table(
            csv.reader(io.StringIO(text), delimiter=delimiter),
            authenticated=authenticated,
        )
    except csv.Error as e:  # e.g. a field over the csv module's size limit
        raise CheckError(f"Could not parse the CSV: {e}.") from None
    info = f"Encoding {encoding}, {DELIMITERS[delimiter]}-delimited"
    if delimiter == ";" and engine.normalize_decimal_commas(
        rows, engine.decimal_comma_columns(header, rows)
    ):
        info += ", decimal commas normalized to decimal points"
    return header, rows, info


def read_xlsx(data, authenticated=False):
    # Shared parser with the authenticated paths (engine.xlsx_sheet):
    # decompression budget, first sheet only, read-only/data-only so
    # formulas yield cached values and macros never run. The free checker
    # then applies its own smaller table caps.
    try:
        with engine.xlsx_sheet(data) as (title, raw_rows):
            header, rows = _table(raw_rows, authenticated=authenticated)
    except CheckError:
        raise
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    return header, rows, f'Sheet "{title}" (first sheet only)'


def read_json(data, authenticated=False):
    # Shared parser with the authenticated paths (engine.parse_json_bytes):
    # flat objects only, nested values refused, keys become columns in
    # first-seen order. The free checker applies its own smaller caps.
    try:
        header, dict_rows, kind = engine.parse_json_bytes(
            data,
            max_rows=engine.MAX_ROWS if authenticated else MAX_ROWS,
            max_scanned=(
                engine.MAX_SCANNED_ROWS if authenticated else MAX_SCANNED_ROWS
            ),
            max_header=engine.MAX_COLUMNS if authenticated else MAX_COLUMNS,
            max_cells=engine.MAX_CELLS if authenticated else None,
            max_text=engine.MAX_TEXT if authenticated else MAX_TEXT_CHARS,
        )
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    folded = [name.casefold() for name in header]
    dupes = sorted({name for name in header if folded.count(name.casefold()) > 1})
    if dupes:
        raise CheckError(
            f"Duplicate column names in the header: {', '.join(dupes)}."
        )
    rows = [[row[name] for name in header] for row in dict_rows]
    label = "JSON array of objects" if kind == "json" else "NDJSON"
    return header, rows, label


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
    if ext in (".json", ".ndjson"):
        if engine.sniff_json_kind(data) is None:
            raise CheckError(
                "That file is not valid JSON. Upload a JSON array of "
                "objects or NDJSON (one object per line)."
            )
        return read_json(data)
    if engine.sniff_json_kind(data) is not None:
        return read_json(data)
    raise CheckError(
        "Upload a .csv, .xlsx, .json, or .ndjson file. Other formats "
        "(including .xls and .xlsm) are not accepted."
    )


def read_paste(text):
    """Pasted checker text: same parsers and caps as an upload.

    JSON and NDJSON are sniffed from the content, like the authenticated
    paste path; anything else goes through the CSV reader, whose delimiter
    sniffing covers TSV. Returns (header, rows, source_info, filename).
    """
    if len(text) > MAX_TEXT_CHARS:
        raise CheckError(
            f"Pasted text can have up to {MAX_TEXT_CHARS:,} characters. "
            "Upload it as a file or split it into smaller pieces."
        )
    data = text.encode("utf-8")
    kind = engine.sniff_json_kind(data)
    if kind is not None:
        header, rows, source_info = read_json(data)
        return header, rows, source_info, f"pasted.{kind}"
    header, rows, source_info = read_csv(data)
    return header, rows, source_info, "pasted.csv"


# ---- contracts and checks -----------------------------------------------------


def _identity_column(name):
    # Token match, not substring: order_id and customer email count,
    # valid, paid, and grid do not.
    tokens = re.split(r"[^a-z0-9]+", name.casefold())
    return any(t in ("id", "email", "sku", "code") for t in tokens)


def infer_contract(name, header, rows):
    columns = []
    for idx, col in enumerate(header):
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        col_type = next(
            (
                t
                for t in ("integer", "number", "date", "email", "boolean")
                if filled and all(engine.type_is_valid(v, t) for v in filled)
            ),
            "string",
        )
        identity = _identity_column(col)
        columns.append(
            _col(
                col,
                col_type,
                required=bool(values) and len(filled) == len(values),
                unique=identity and bool(filled) and len(set(filled)) == len(filled),
            )
        )
    return {"name": name, "columns": columns}


def suggest_checks(header, rows, contract):
    """Stricter checks worth offering on an inferred contract.

    Inference only asserts what this one file already satisfies, so a
    dirty first file can pass clean: blanks make a column not required,
    a negative amount sets no minimum. These heuristics name the checks
    a person would probably want, with the counts behind each one. They
    are suggestions only, never applied unless the visitor picks them.
    Order is deterministic (contract column order, then required,
    minimum, unique) so a re-run form can reference them by index.
    """
    by_name = {c["name"]: c for c in contract["columns"]}
    suggestions = []
    for idx, name in enumerate(header):
        col = by_name.get(name)
        if col is None:
            continue
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        blanks = len(values) - len(filled)
        if not col["required"] and blanks and len(filled) > blanks:
            suggestions.append(
                {
                    "column": name,
                    "rule": "required",
                    "label": f"Require {name} on every row",
                    "reason": (
                        f"{len(filled)} of {len(values)} rows have a value; "
                        f"{blanks} {'is' if blanks == 1 else 'are'} blank."
                    ),
                }
            )
        if col["type"] in ("integer", "number") and col["min"] is None:
            negatives = sum(1 for v in filled if _num(v) is not None and _num(v) < 0)
            if negatives:
                suggestions.append(
                    {
                        "column": name,
                        "rule": "min",
                        "label": f"Require {name} to be at least 0",
                        "reason": (
                            f"{negatives} of {len(filled)} values "
                            f"{'is' if negatives == 1 else 'are'} negative."
                        ),
                    }
                )
        identity = _identity_column(name)
        if identity and not col["unique"] and filled:
            dupes = len(filled) - len(set(filled))
            if dupes:
                suggestions.append(
                    {
                        "column": name,
                        "rule": "unique",
                        "label": f"Require {name} to be unique",
                        "reason": (
                            f"{dupes} value{'s repeat' if dupes != 1 else ' repeats'} "
                            f"across {len(filled)} filled rows."
                        ),
                    }
                )
    return suggestions


def apply_suggestions(contract, suggestions, indexes):
    """Copy of contract with the picked suggestions applied, plus labels."""
    picked = [
        suggestions[i] for i in dict.fromkeys(indexes) if 0 <= i < len(suggestions)
    ]
    columns = [dict(c) for c in contract["columns"]]
    by_name = {c["name"]: c for c in columns}
    for s in picked:
        col = by_name.get(s["column"])
        if col is None:
            continue
        if s["rule"] == "required":
            col["required"] = True
        elif s["rule"] == "min":
            col["min"] = 0
        elif s["rule"] == "unique":
            col["unique"] = True
    updated = {"name": contract["name"], "columns": columns}
    if contract.get("cross_rules"):
        updated["cross_rules"] = [dict(r) for r in contract["cross_rules"]]
    if contract.get("expected_lists"):
        updated["expected_lists"] = {
            name: list(values)
            for name, values in contract["expected_lists"].items()
        }
    return updated, [s["label"] for s in picked]


def run_check(template_slug, filename, header, rows, contract=None):
    info = []
    if _entry(template_slug) is not None:
        tpl = _entry(template_slug)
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
        # Cross-field rules ride along only when every column they
        # reference is being checked; a rule about an absent optional
        # column cannot be judged and the absent column is already
        # disclosed above.
        checked = {c["name"] for c in contract["columns"]}
        rules = [
            dict(rule)
            for rule in tpl.get("cross_rules") or []
            if all(
                name in checked
                for name in engine.cross_rule_columns(rule)
            )
        ]
        if rules:
            contract["cross_rules"] = rules
        keyed = [{mapping[i]: v for i, v in enumerate(r) if i in mapping} for r in rows]
        absent = [c["name"] for c in tpl["columns"] if c["name"] not in present]
        extra = [h for i, h in enumerate(header) if i not in mapping]
        if absent:
            info.append("Contract columns not in this file, so not checked: " + ", ".join(absent))
        if extra:
            info.append("File columns the template does not check: " + ", ".join(extra))
        limit, note = tpl.get("row_note", (None, None))
        if limit and len(rows) > limit:
            info.append(note)
    else:
        if contract is None:
            stem = os.path.splitext(os.path.basename(filename or ""))[0][:100]
            contract = infer_contract(stem or "Inferred contract", header, rows)
        keyed = [dict(zip(header, r)) for r in rows]

    counts = engine.ViolationCounts()
    result = engine.validate(keyed, contract, counts=counts)
    checks = (_entry(template_slug) or {}).get("checks")
    if checks and keyed and keyed[0]:
        _, extra_checks = checks(keyed, counts)
        result.update(counts.result())
        result["violations"].sort(key=lambda v: v["row"] or 0)
        result["checks_run"] += extra_checks
        errors = counts.total
        result["summary"]["errors"] = errors
        result["passed"] = errors == 0
        result["score"] = max(
            0.0, round(100 * (1 - errors / max(1, result["checks_run"])), 1)
        )
        for column, stats in result["column_stats"].items():
            stats["violations"] = counts.columns[column]
    return contract, result, info


# ---- pending contract ("save as recurring contract") ---------------------------


def _compact(contract):
    # Keep only set keys so the save form's hidden field stays small.
    # Identity checks, not `in`: a minimum of 0 is a real rule and
    # 0 == False would silently drop it.
    compact = {
        "name": contract["name"],
        "columns": [
            {k: v for k, v in c.items() if v is not None and v is not False}
            for c in contract["columns"]
        ],
    }
    if contract.get("cross_rules"):
        compact["cross_rules"] = [dict(r) for r in contract["cross_rules"]]
    if contract.get("expected_lists"):
        compact["expected_lists"] = {
            name: list(values)
            for name, values in contract["expected_lists"].items()
        }
    return compact


def _limit(value, col_type):
    """A whitelisted min/max: a finite number, or an ISO date string
    for a date column. Anything else becomes no limit."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    if col_type == "date" and isinstance(value, str):
        try:
            datetime.datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None
        return value
    return None


_CROSS_RULE_KEYS = {
    "date_order": ("kind", "left", "right", "severity"),
    "compare": ("kind", "left", "op", "right", "tolerance", "severity"),
    "product": (
        "kind", "left", "right", "result",
        "tolerance", "relative_tolerance", "severity",
    ),
    "required_if": (
        "kind", "when_column", "when_value", "column", "severity",
    ),
    "sum_equals": (
        "kind", "column", "expected", "expected_column", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "balance": (
        "kind", "left", "right", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "total_band": (
        "kind", "column", "min", "max",
        "filter_column", "filter_values", "severity",
    ),
    "row_count_band": ("kind", "min_rows", "max_rows", "severity"),
    "group_unique": (
        "kind", "column", "group_by",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_sum_equals": (
        "kind", "column", "group_by", "expected", "expected_column",
        "tolerance", "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_count_band": (
        "kind", "group_by", "min_rows", "max_rows",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
}


def cross_rule_keys(kind):
    """Whitelisted keys for a cross-rule kind, or None if unknown."""
    return _CROSS_RULE_KEYS.get(kind)


def sanitize_expected_lists(raw):
    """Whitelisted named expected lists from untrusted input.

    Keeps only well-shaped name-to-values entries within the
    contract caps; anything else is dropped, and a rule that
    referenced a dropped list is dropped whole by
    sanitize_cross_rules rather than silently weakened.
    """
    if not isinstance(raw, dict):
        return {}
    lists = {}
    for name, values in list(raw.items())[:engine.MAX_EXPECTED_LISTS]:
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= engine.MAX_EXPECTED_LIST_NAME
            or name != name.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
            or engine.group_values_problem(values)
        ):
            continue
        lists[name] = list(values)
    return lists


def sanitize_cross_rules(raw_rules, column_names, list_names=None):
    """Whitelisted cross-field rules referencing kept columns only.

    Rules with an unknown kind, unknown columns, or nonsense values
    are dropped, matching how untrusted columns are handled; the
    surviving rules still go through engine.validate_contract with
    the rest of the contract. A grouped rule referencing a named
    expected list survives only when that list survived too
    (list_names); dropping just the reference would silently
    weaken the rule, so the rule drops whole.
    """
    if not isinstance(raw_rules, list):
        return []
    rules = []
    for raw in raw_rules[:engine.MAX_CROSS_RULES]:
        if not isinstance(raw, dict):
            continue
        keys = _CROSS_RULE_KEYS.get(raw.get("kind"))
        if keys is None:
            continue
        if (
            ("expected_groups" in raw or "expected_list" in raw
             or "strict_groups" in raw)
            and "expected_groups" not in keys
        ) or (
            raw.get("strict_groups") is True
            and not raw.get("expected_groups")
            and not raw.get("expected_list")
        ) or (
            raw.get("expected_groups") and raw.get("expected_list")
        ) or (
            raw.get("expected_list")
            and raw.get("expected_list") not in (list_names or set())
        ):
            # Stripping expected/strict data would silently
            # weaken the rule; drop it whole instead.
            continue
        rule = {
            key: raw.get(key)
            for key in keys
            if raw.get(key) is not None
            and (key != "severity" or raw.get(key) == "warning")
            and (key != "strict_groups" or raw.get(key) is True)
        }
        if any(
            name not in column_names
            for name in engine.cross_rule_columns(rule)
        ):
            continue
        rules.append(rule)
    return rules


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
        col_type = c.get("type") if c.get("type") in TYPES else "string"
        columns.append(
            {
                "name": name,
                "type": col_type,
                "required": c.get("required") is True,
                "unique": c.get("unique") is True,
                "min": _limit(c.get("min"), col_type),
                "max": _limit(c.get("max"), col_type),
                "pattern": c.get("pattern")
                if c.get("pattern") in TEMPLATE_PATTERNS
                else None,
                "allowed": [str(a)[:200] for a in allowed[:100]]
                if isinstance(allowed, list) and allowed
                else None,
            }
        )
    for column, raw_column in zip(columns, raw["columns"]):
        if (
            isinstance(raw_column, dict)
            and raw_column.get("date_format") in engine.DATE_FORMATS
            and column["type"] == "date"
        ):
            column["date_format"] = raw_column["date_format"]
        if isinstance(raw_column, dict) and raw_column.get("severity") == "warning":
            column["severity"] = "warning"
        if isinstance(raw_column, dict) and "severity_rules" in raw_column:
            raw_overrides = raw_column["severity_rules"]
            if not isinstance(raw_overrides, dict) or any(
                kind not in engine.SEVERITY_RULES
                or value not in engine.SEVERITIES
                for kind, value in raw_overrides.items()
            ):
                # Never silently drop an override: dropping an error
                # override on a warning column would downgrade a
                # failing rule to a warning without anyone choosing it.
                return None
            overrides = {
                kind: value
                for kind, value in raw_overrides.items()
                if value != column.get("severity", "error")
            }
            if overrides:
                column["severity_rules"] = overrides
    if not columns:
        return None
    for column in columns:
        low, high = column["min"], column["max"]
        if low is not None and high is not None and low > high:
            return None
    contract = {
        "name": str(raw.get("name") or "").strip()[:engine.MAX_NAME] or "Checked file",
        "columns": columns,
    }
    lists = sanitize_expected_lists(raw.get("expected_lists"))
    if raw.get("expected_lists") is not None and (
        lists != raw.get("expected_lists")
    ):
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect; refuse
        # the contract instead of dropping protection quietly.
        return None
    raw_rules = raw.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and (
            (
                rule.get("expected_list")
                and rule.get("expected_list") not in lists
            )
            or (
                rule.get("expected_groups")
                and rule.get("expected_list")
            )
        )
        for rule in raw_rules
    ):
        return None
    rules = sanitize_cross_rules(raw_rules, seen, set(lists))
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=contract["name"], check_patterns=True)
    except ValueError:
        return None
    return contract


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
    try:
        return _create_dataset(db_path, user_id, contract)
    except store.QuotaExceeded:
        # At the dataset quota the pending contract cannot be saved.
        # Login still succeeds; the user frees a dataset and re-checks.
        return None


def _create_dataset(db_path, user_id, contract):
    dataset_id = store.create_dataset(db_path, user_id, contract["name"], contract)
    return url_for("dataset_detail", dataset_id=dataset_id)


# ---- routes -------------------------------------------------------------------


def _form_page(template_name, slug=None, error=None, status=200):
    tpl = TEMPLATES.get(slug)
    ex = EXAMPLES.get(slug)
    required_contract = template_contract(slug, "required") if tpl else None
    return render_template(
        template_name,
        templates=TEMPLATES,
        examples=EXAMPLES,
        slug=slug,
        tpl=tpl,
        ex=ex,
        error=error,
        max_rows=MAX_ROWS,
        save_json=(
            json.dumps(_compact(template_contract(slug)))
            if tpl
            else json.dumps(_compact(example_contract(slug)))
            if ex
            else None
        ),
        save_required_json=(
            json.dumps(_compact(required_contract)) if required_contract else None
        ),
        template_total_columns=len(tpl["columns"]) if tpl else 0,
        template_required_columns=(
            len(required_contract["columns"]) if required_contract else 0
        ),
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
    slug = slug if _entry(slug) is not None else None
    page = "example.html" if slug in EXAMPLES else "check.html"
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
    except engine.ValidationBusy as exc:
        return _form_page(page, slug, str(exc), 429)
    finally:
        _release()


@engine.validation_job
def _check_upload(page, slug):
    upload = request.files.get("file")
    has_upload = bool(upload and upload.filename)
    paste_text = request.form.get("paste_text", "")
    has_paste = bool(paste_text.strip())
    if has_upload and has_paste:
        return _form_page(
            page, slug, "Choose a file or paste text, not both.", 400
        )
    if not has_upload and not has_paste:
        return _form_page(
            page,
            slug,
            "Choose a CSV, XLSX, JSON, or NDJSON file, or paste CSV, "
            "TSV, JSON, or NDJSON text to check.",
            400,
        )
    # A re-run with suggested checks posts the inferred contract back
    # with the rows serialized as CSV. The contract is untrusted input
    # and goes through the same whitelist as a saved contract; it only
    # ever checks the visitor's own rows, which are still not stored.
    contract = None
    applied = []
    raw_contract = request.form.get("contract_json", "") if slug is None else ""
    try:
        if has_upload:
            header, rows, source_info = read_upload(upload.filename, upload.read())
            filename = engine.shorten(upload.filename, engine.MAX_FILENAME)
        elif raw_contract:
            # Re-run rows were serialized as comma CSV by the result
            # page; force that dialect so semicolons or tabs inside
            # values cannot split columns on the way back in.
            header, rows, source_info = read_csv(
                paste_text.encode("utf-8"), delimiter=","
            )
            filename = engine.shorten(
                request.form.get("filename", "") or "pasted.csv",
                engine.MAX_FILENAME,
            )
        else:
            header, rows, source_info, filename = read_paste(paste_text)
    except CheckError as e:
        return _form_page(page, slug, str(e), 400)
    if raw_contract:
        try:
            parsed = (
                json.loads(raw_contract)
                if len(raw_contract) <= SAVE_FIELD_MAX
                else None
            )
        except (ValueError, RecursionError):
            parsed = None
        contract = sanitize_contract(parsed)
        if contract is None:
            return _form_page(
                page,
                slug,
                "That contract could not be read. Check the file again.",
                400,
            )
        indexes = []
        for value in request.form.getlist("apply_suggestion"):
            try:
                indexes.append(int(value))
            except ValueError:
                continue
        contract, applied = apply_suggestions(
            contract, suggest_checks(header, rows, contract), indexes
        )
    try:
        contract, result, info = run_check(
            slug, filename, header, rows, contract=contract
        )
    except ValueError as exc:
        return _form_page(page, slug, str(exc), 400)
    suggestion = suggest_template(header) if slug is None else None
    bad = result["bad_rows"]
    payload = {
        "header": header,
        "rows": rows,
        "bad": bad,
        "violations": [
            [v["row"] or "", v["column"], v["rule"], v["message"], v["value"] or ""]
            for v in result["violations"]
        ],
    }
    if result["violations_truncated"]:
        payload["violations"].append(["", "", "truncated", engine.truncation_notice(result), ""])
    inferred = slug is None
    suggestions = suggest_checks(header, rows, contract) if inferred else []
    rerun_csv = ""
    if inferred and suggestions:
        # Rows are never stored, so the re-run form carries them back
        # as CSV text in the page, under the same caps on the way in.
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        writer.writerows(rows)
        rerun_csv = buf.getvalue()
    return render_template(
        "check_result.html",
        templates=TEMPLATES,
        tpl=_entry(slug),
        slug=slug,
        filename=filename,
        result=result,
        contract=contract,
        save_json=json.dumps(_compact(contract)),
        info=info,
        source_info=source_info,
        payload=payload,
        bad_count=len(bad),
        shown=result["violations"][:200],
        suggestion_slug=suggestion[0] if suggestion else None,
        suggestion_tpl=TEMPLATES[suggestion[0]] if suggestion else None,
        suggestion_matched=suggestion[1] if suggestion else 0,
        suggestion_headers=suggestion[2] if suggestion else 0,
        inferred=inferred,
        check_suggestions=suggestions,
        applied_suggestions=applied,
        rerun_csv=rerun_csv,
        contract_json=json.dumps(_compact(contract)),
    )


@bp.route("/check/<slug>")
def template_page(slug):
    if slug not in TEMPLATES:
        abort(404)
    return _form_page("check.html", slug)


@bp.route("/examples")
def examples_index():
    return render_template(
        "examples.html",
        examples=EXAMPLES,
        canonical_url=public_base() + "/examples",
    )


@bp.route("/examples/<slug>")
def example_page(slug):
    if slug not in EXAMPLES:
        abort(404)
    return _form_page("example.html", slug)


@bp.route("/examples/<slug>/sample.csv")
def example_sample(slug):
    ex = EXAMPLES.get(slug)
    if ex is None:
        abort(404)
    return Response(
        ex["sample"],
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{slug}-sample.csv"'
        },
    )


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
    form_slug = request.form.get("template", "")
    if contract is None and form_slug not in EXAMPLES:
        # Example saves rebuild server-side below and never read the
        # hidden field, so a missing or garbled field cannot block them.
        return redirect(url_for("checker.check"))
    form_variant = request.form.get("template_variant", "")
    if form_slug in EXAMPLES:
        # Example-page save: rebuild the full example contract
        # server-side, whatever the hidden form field carried.
        contract = example_contract(form_slug)
        session.pop("measurement_template_variant", None)
    elif form_slug in TEMPLATES and form_variant in TEMPLATE_VARIANTS:
        # Template-page save: rebuild the chosen variant server-side so
        # the saved contract always matches the disclosed column count,
        # whatever the hidden form field carried.
        variant_contract = template_contract(form_slug, form_variant)
        if variant_contract is None:
            return _form_page(
                "check.html",
                form_slug,
                "That template has no required-only contract. "
                "Save the full template, or trim it in the builder.",
                400,
            )
        contract = variant_contract
        session["measurement_template_variant"] = form_variant
    else:
        session.pop("measurement_template_variant", None)
    if _entry(form_slug) is not None or form_slug == "inferred":
        session["measurement_last_slug"] = form_slug
        session["measurement_template_slug"] = form_slug
    db_path = current_app.config["DB_PATH"]
    if session.get("user_id"):
        try:
            return redirect(_create_dataset(db_path, session["user_id"], contract))
        except store.QuotaExceeded as exc:
            return _form_page("check.html", error=str(exc), status=400)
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
    return {
        "public_base": public_base,
        "describe_cross_rule": engine.describe_cross_rule,
    }


def _public_urls():
    root = public_base()
    return [
        root + p
        for p in (
            "/",
            "/check",
            *(f"/check/{s}" for s in TEMPLATES),
            "/examples",
            *(f"/examples/{s}" for s in EXAMPLES),
            "/api-docs",
            "/changelog",
            "/privacy",
            "/terms",
            "/accessibility",
            "/beta-terms",
            "/account-help",
        )
    ]


@bp.route("/api-docs")
def api_docs():
    return render_template(
        "api_docs.html", canonical_url=public_base() + "/api-docs"
    )


@bp.route("/accessibility")
def accessibility_page():
    return render_template(
        "accessibility.html",
        canonical_url=public_base() + "/accessibility",
    )


@bp.route("/changelog")
def changelog_page():
    return render_template(
        "changelog.html",
        entries=changelog.ENTRIES,
        canonical_url=public_base() + "/changelog",
    )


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
