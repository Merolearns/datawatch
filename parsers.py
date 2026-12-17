"""Delivery file parsers: CSV, delimited text, XLSX, and JSON.

Extracted verbatim from engine.py (track ER). engine re-exports every
name here, including the parser cap constants, so existing callers are
unchanged. Patch targets for parser caps live in this module.
"""

import csv
import datetime
import hashlib
import io
import json
import math
import re
import time
import zipfile
from contextlib import contextmanager


MAX_TEXT = 5_000_000
MAX_ROWS = 20_000
MAX_SCANNED_ROWS = 25_000
MAX_HEADER = 200
MAX_RAW_WIDTH = 1_000
MAX_CELL = 50_000
MAX_CELLS = 500_000
# XLSX decompression budget, shared by the free checker and every
# authenticated path. Declared zip sizes can lie, so entries are really
# decompressed against this budget before openpyxl sees the file.
XLSX_MAX_UNCOMPRESSED = 50 * 1024 * 1024
XLSX_MAX_ENTRIES = 1000
# openpyxl is slow at the cell cap; a wall-clock bound keeps one workbook
# from holding a validation slot (or the scheduler thread) for minutes.
XLSX_PARSE_DEADLINE = 60  # seconds
XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)
JSON_CONTENT_TYPES = frozenset(
    ("application/json", "application/x-ndjson", "application/ndjson")
)
# Same wall-clock bound as XLSX: one delivery must not hold a validation
# slot (or the scheduler thread) for minutes.
JSON_PARSE_DEADLINE = 60  # seconds
# Key-count bounds are enforced by a pre-scan before decoding: the C
# scanner builds every key/value pair of an object before the
# object_pairs_hook runs, so a single 400k-key object materialized
# ~120 MB before the per-object cap could refuse it. Bodies at or
# below this size cannot hold enough keys to matter and skip the scan.
JSON_PRECHECK_MIN_BYTES = 65_536
# A structural segment (between braces) longer than this with no row
# boundary inside suggests one giant object; it only triggers the
# exact scan, which is what actually refuses.
JSON_SEGMENT_TRIGGER = 262_144
# Delimiters the shared text parser can sniff. Comma is the stored form;
# semicolon, tab, and pipe deliveries are normalized to comma CSV.
DELIMITERS = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}


def csv_records(text, delimiter=","):
    """Yield the header and numbered data records using DictReader semantics."""
    if text is None:
        return
    if len(text) > MAX_TEXT:
        raise ValueError(f"CSV can have up to {MAX_TEXT:,} text characters.")
    if not text.strip():
        return
    width = cells = chars = rows = 0
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
    for scanned, raw in enumerate(reader, 1):
        if scanned > MAX_SCANNED_ROWS:
            raise ValueError(f"CSV can have up to {MAX_SCANNED_ROWS:,} scanned rows, including the header and blank rows.")
        if len(raw) > MAX_RAW_WIDTH:
            raise ValueError(f"A raw CSV row can have up to {MAX_RAW_WIDTH:,} fields.")
        for value in raw:
            if len(value) > MAX_CELL:
                raise ValueError(f"A CSV cell can have up to {MAX_CELL:,} characters.")
            chars += len(value)
        if chars > MAX_TEXT:
            raise ValueError(f"CSV can have up to {MAX_TEXT:,} characters of cell text.")
        if scanned == 1:
            width = len(raw)
            if width > MAX_HEADER:
                raise ValueError(f"CSV can have up to {MAX_HEADER} header columns.")
            header = [name.strip() for name in raw]
            if len(set(header)) != width:
                raise ValueError("duplicate column names in CSV header")
            if any(
                re.search(r"[\u202a-\u202e\u2066-\u2069\ufeff]", name)
                for name in header
            ):
                raise ValueError(
                    "A CSV header contains invisible direction-control "
                    "characters; remove them and try again."
                )
            yield header
        elif raw:
            rows += 1
            cells += max(width, len(raw))
            if rows > MAX_ROWS:
                raise ValueError(f"CSV can have up to {MAX_ROWS:,} data rows.")
            if cells > MAX_CELLS:
                raise ValueError(f"CSV can have up to {MAX_CELLS:,} cells, including missing and extra fields.")
            yield raw


def parse_csv_text(text: str) -> list[dict]:
    records = csv_records(text)
    header = next(records, [])
    width = len(header)
    rows = []
    for raw in records:
        row = dict(zip(header, raw))
        for name in header[len(raw):]:
            row[name] = ""
        if len(raw) > width:
            row[None] = raw[width:]
        rows.append(row)
    return rows


def decode_text_bytes(data):
    """Decode a delivered text file. Returns (text, encoding label).

    Excel and European client exports arrive as UTF-16 with a BOM,
    UTF-8 with or without a BOM, or Windows-1252 (smart quotes and
    accented names). UTF-8 is tried strictly first; Windows-1252 is
    the fallback only when UTF-8 fails, and its undefined bytes still
    refuse. Binary garbage is refused with a plain error instead of
    being decoded into mojibake that would validate as data.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            raise ValueError(
                "That file does not look like text. Save it as UTF-8 "
                "or UTF-16 CSV and try again."
            ) from None
        label = "UTF-16"
    else:
        try:
            text = data.decode("utf-8-sig")
            label = "UTF-8"
        except UnicodeDecodeError:
            try:
                text = data.decode("cp1252")
                # A fallback guess: other single-byte encodings
                # decode to plausible mojibake, so say assumed.
                label = "Windows-1252 (assumed)"
            except UnicodeDecodeError:
                raise ValueError(
                    "Could not read the file's text encoding. "
                    "Save it as UTF-8 CSV and try again."
                ) from None
    # NUL and other controls (tab and line breaks aside) anywhere in
    # the file mean this is not a text delivery, whatever it decoded
    # as. The scan covers the full text; a clean header must not
    # smuggle binary past it.
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ValueError(
            "That file does not look like text. Save it as UTF-8 "
            "or UTF-16 CSV and try again."
        )
    return text, label


def sniff_delimiter(text):
    """Pick the delimiter the header line actually uses.

    Each candidate parses the first lines quote-aware; the winner has
    more than one header field and consistent field counts across
    rows. Comma wins ties and single-column files, so a comma file
    whose values contain semicolons or tabs stays comma. A declared
    CSV content type never forces comma: the header decides.
    """
    if not text.strip():
        return ","
    # Records, not physical lines: a quoted field with embedded
    # newlines is one record. The sample is bounded; header evidence
    # lives at the top of the file.
    sample = text.lstrip("\ufeff")[:262_144]
    best, best_score = ",", None
    for delimiter in DELIMITERS:
        try:
            counts = []
            for row in csv.reader(io.StringIO(sample), delimiter=delimiter):
                if row:
                    counts.append(len(row))
                if len(counts) >= 20:
                    break
        except csv.Error:
            continue
        if not counts or counts[0] < 2:
            continue
        consistent = sum(1 for count in counts if count == counts[0])
        # Header width first, then row consistency; comma is tried
        # first and only a strictly better score replaces it.
        score = (consistent, counts[0])
        if best_score is None or score > best_score:
            best, best_score = delimiter, score
    return best


# European decimal-comma numbers in semicolon files: 1234,56 and
# 1.234.567,89 (dots group thousands). Plain integers and dot-decimal
# values are left alone, and comma files never get this treatment:
# there a comma is the delimiter, so guessing would corrupt data.
_DECIMAL_COMMA = re.compile(r"^-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d+$")


_PLAIN_NUMBER = re.compile(r"^-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")


def decimal_comma_columns(header, records):
    """Indexes of columns that are unambiguously numeric with decimal
    commas: every filled cell is number-shaped and at least one uses
    a decimal comma. Used when no contract declares column types, so
    a text column that merely contains a value like 1,50 among words
    is never rewritten."""
    indexes = []
    for index in range(len(header)):
        filled = [r[index].strip() for r in records if index < len(r) and r[index].strip()]
        if filled and any(_DECIMAL_COMMA.match(v) for v in filled) and all(
            _DECIMAL_COMMA.match(v) or _PLAIN_NUMBER.match(v) for v in filled
        ):
            indexes.append(index)
    return indexes


def normalize_decimal_commas(records, indexes=None):
    """Rewrite decimal-comma cells to decimal points in place.

    Only the given column indexes are touched (all columns when None,
    for direct callers that already scoped the records). Headers are
    never passed here. Returns how many cells changed, for
    source-info disclosure.
    """
    changed = 0
    for record in records:
        targets = range(len(record)) if indexes is None else indexes
        for index in targets:
            if index >= len(record):
                continue
            stripped = record[index].strip()
            if _DECIMAL_COMMA.match(stripped):
                record[index] = stripped.replace(".", "").replace(",", ".")
                changed += 1
    return changed


def parse_delimited_text(text, delimiter=None, numeric_columns=None):
    """Parse delivered delimited text under the shared caps.

    Returns (header, row dicts, stored_text, info) where stored_text
    is the normalized comma-CSV form kept for re-checks and downloads
    (the original text when it already is comma CSV), and info is a
    plain source description such as "semicolon-delimited, decimal
    commas normalized to decimal points".
    """
    if delimiter is None:
        delimiter = sniff_delimiter(text or "")
    records = list(csv_records(text, delimiter=delimiter))
    if not records:
        return [], [], text or "", f"{DELIMITERS[delimiter]}-delimited"
    header, raw_rows = records[0], records[1:]
    decimal_commas = 0
    if delimiter == ";":
        # With a contract, only its numeric columns normalize, so a
        # declared string column keeps 1,50 exactly as sent. Without
        # one, only unambiguously numeric columns do.
        if numeric_columns is not None:
            indexes = [
                i for i, name in enumerate(header) if name in numeric_columns
            ]
        else:
            indexes = decimal_comma_columns(header, raw_rows)
        decimal_commas = normalize_decimal_commas(raw_rows, indexes)
    rows = []
    width = len(header)
    for raw in raw_rows:
        row = dict(zip(header, raw))
        for name in header[len(raw):]:
            row[name] = ""
        if len(raw) > width:
            row[None] = raw[width:]
        rows.append(row)
    info = f"{DELIMITERS[delimiter]}-delimited"
    if decimal_commas:
        info += ", decimal commas normalized to decimal points"
        stored = None
    elif delimiter != ",":
        stored = None
    else:
        stored = text
    if stored is None:
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(raw_rows)
        stored = output.getvalue()
    return header, rows, stored, info


def is_xlsx_bytes(data) -> bool:
    """Zip local-file magic. Content sniffing only; the workbook itself is
    still fully validated by the parser before anything is stored."""
    return bool(data) and data[:4] == b"PK\x03\x04"


def check_xlsx_zip(data):
    """Decompress every entry with a real byte budget; declared sizes in
    the zip directory can lie."""
    too_big = ValueError("That workbook expands too large to check safely.")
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
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 - bad CRC, encryption, odd compression
        raise ValueError("That file is not a valid XLSX workbook.") from None


@contextmanager
def xlsx_sheet(data):
    """Yield (sheet title, raw value rows) for the first sheet only.

    Read-only and data-only: formula cells yield their cached value (or
    None when the file carries none), formulas are never evaluated, and
    macros are never executed. The declared dimension range is ignored so
    rows follow the real cells; callers bound them with their own caps.
    """
    import openpyxl  # only needed for XLSX uploads

    check_xlsx_zip(data)
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        ws.reset_dimensions()
    except Exception:  # noqa: BLE001 - any parser failure is a bad upload
        raise ValueError("That file is not a valid XLSX workbook.") from None

    def rows():
        # Malformed sheet XML surfaces during iteration, and openpyxl
        # raises ValueError for it; convert here so callers' own cap
        # errors (also ValueErrors, raised while consuming) stay intact.
        deadline = time.monotonic() + XLSX_PARSE_DEADLINE
        try:
            for index, row in enumerate(ws.iter_rows(values_only=True)):
                if index % 512 == 511 and time.monotonic() > deadline:
                    raise TimeoutError
                yield row
        except TimeoutError:
            raise ValueError(
                "That XLSX file took too long to read. Split it into "
                "smaller files or save it as CSV and try again."
            ) from None
        except Exception:  # noqa: BLE001
            raise ValueError("That file is not a valid XLSX workbook.") from None

    try:
        yield ws.title, rows()
    finally:
        wb.close()


def xlsx_cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime.datetime, datetime.date)):
        # Excel serial dates arrive here as real dates when the cell
        # carries a date format; normalize to ISO text.
        return value.strftime("%Y-%m-%d")
    if isinstance(value, datetime.time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip().strip("\ufeff")


def parse_xlsx_bytes(data):
    """Parse the first sheet into (header, row dicts) under the same caps
    as authenticated CSV. Blank rows are skipped and trailing blank header
    cells are trimmed, matching how spreadsheets are usually saved; a
    value beyond the header width is an error, never silently dropped."""
    header = None
    rows = []
    chars = cells = 0
    with xlsx_sheet(data) as (_title, raw_rows):
        for scanned, raw in enumerate(raw_rows, 1):
            if scanned > MAX_SCANNED_ROWS:
                raise ValueError(
                    f"XLSX can have up to {MAX_SCANNED_ROWS:,} scanned rows, "
                    "including the header and blank rows."
                )
            if len(raw) > MAX_RAW_WIDTH:
                raise ValueError(
                    f"A raw XLSX row can have up to {MAX_RAW_WIDTH:,} fields."
                )
            values = [xlsx_cell_text(v) for v in raw]
            for value in values:
                if len(value) > MAX_CELL:
                    raise ValueError(
                        f"An XLSX cell can have up to {MAX_CELL:,} characters."
                    )
                if "\x00" in value:
                    raise ValueError("An XLSX cell contains a NUL character.")
                chars += len(value)
            if chars > MAX_TEXT:
                raise ValueError(
                    f"XLSX can have up to {MAX_TEXT:,} characters of cell text."
                )
            if header is None:
                while values and not values[-1]:
                    values.pop()
                if not values:
                    continue
                if len(values) > MAX_HEADER:
                    raise ValueError(
                        f"XLSX can have up to {MAX_HEADER} header columns."
                    )
                if "" in values:
                    raise ValueError(
                        f"Column {values.index('') + 1} has no header name."
                    )
                if len(set(values)) != len(values):
                    raise ValueError("duplicate column names in XLSX header")
                header = values
                continue
            if not any(values):
                continue
            if len(rows) >= MAX_ROWS:
                raise ValueError(f"XLSX can have up to {MAX_ROWS:,} data rows.")
            width = len(header)
            if any(values[width:]):
                last = max(i for i, v in enumerate(values) if v) + 1
                raise ValueError(
                    f"Data row {len(rows) + 1} has {last} fields but the "
                    f"header has {width}. Add header names for the extra "
                    "values or remove them."
                )
            cells += width
            if cells > MAX_CELLS:
                raise ValueError(
                    f"XLSX can have up to {MAX_CELLS:,} cells, including "
                    "missing fields."
                )
            padded = (values + [""] * width)[:width]
            rows.append(dict(zip(header, padded)))
    if header is None:
        raise ValueError("That XLSX file is empty (first sheet).")
    return header, rows


def _json_text(data):
    """Decode JSON bytes as UTF-8 (BOM tolerated) or raise ValueError."""
    if b"\x00" in data[:4096]:
        raise ValueError("That file does not look like JSON text.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("JSON must be UTF-8 text.") from None


def sniff_json_kind(data):
    """Content sniff: "json" for an array of objects, "ndjson" for one
    JSON object per line, else None. Cheap structural check only; the
    parser still validates every row and cap. A CSV whose first line is
    a JSON object would sniff as NDJSON, the same content-decides rule
    XLSX magic bytes already follow."""
    try:
        text = _json_text(data)
    except ValueError:
        return None
    stripped = text.lstrip()
    if stripped.startswith("["):
        return "json"
    if stripped.startswith("{"):
        first = next((line for line in text.splitlines() if line.strip()), "")
        if len(first) > JSON_PRECHECK_MIN_BYTES:
            # Never materialize a huge first line just to sniff it; the
            # parser's key pre-scan refuses oversize objects fast and
            # validates the rest.
            return "ndjson"
        try:
            value = json.loads(first)
        except (ValueError, RecursionError):
            return None
        if isinstance(value, dict):
            return "ndjson"
    return None


_JSON_TOKEN_RE = re.compile(rb'"(?:\\.|[^"\\])*"|[{}[\]:]')


def _json_exact_key_scan(data, label, max_total_keys, max_scanned):
    """Exact key/object counts over structural tokens, early exit.

    String contents are skipped by the token pattern, so braces and
    colons inside cell text never count. Colons are attributed to the
    innermost enclosing object, which is where valid JSON puts them.
    Malformed structure stops the scan without refusing; the decoder
    produces the real error for those files."""
    stack = []
    total_keys = 0
    objects = 0
    for match in _JSON_TOKEN_RE.finditer(data):
        token = match.group()[:1]
        if token == b'"':
            continue
        if token == b"{":
            objects += 1
            if objects > max_scanned:
                raise ValueError(
                    f"{label} can have up to {max_scanned:,} scanned rows."
                )
            stack.append(0)
        elif token == b"[":
            stack.append(-1)
        elif token == b"}" or token == b"]":
            if not stack:
                return
            stack.pop()
        else:  # colon: one key in the innermost object
            total_keys += 1
            if total_keys > max_total_keys:
                raise ValueError(
                    f"{label} can have up to {max_total_keys:,} keys."
                )
            if stack and stack[-1] >= 0:
                stack[-1] += 1
                if stack[-1] > MAX_RAW_WIDTH:
                    raise ValueError(
                        f"A JSON object can have up to "
                        f"{MAX_RAW_WIDTH:,} keys."
                    )


def _json_key_precheck(data, label, max_total_keys, max_scanned):
    """Refuse key-count abuse before the decoder materializes it.

    Cheap C-speed counts decide whether the exact token scan is
    needed at all, so ordinary files (including a cap-size grid)
    never pay for it. The fast counts can overcount when cell text
    contains key-like patterns; that only triggers the exact scan,
    which is the sole refuser. They can undercount when colons are
    spaced, so structural segment length is a trigger too: one giant
    object has no row boundary for hundreds of kilobytes."""
    if len(data) <= JSON_PRECHECK_MIN_BYTES:
        return
    trigger = data.count(b'":') > max_total_keys
    if not trigger and data.count(b"{") > max_scanned:
        trigger = True
    if not trigger:
        for chunk in data.split(b"}"):
            if len(chunk) > 4096 and chunk.count(b'":') > MAX_RAW_WIDTH:
                trigger = True
                break
            if (
                len(chunk) > JSON_SEGMENT_TRIGGER
                and chunk.count(b":") > MAX_RAW_WIDTH
            ):
                trigger = True
                break
    if not trigger:
        for segment in data.split(b"{"):
            if (
                len(segment) > JSON_SEGMENT_TRIGGER
                and segment.count(b":") > MAX_RAW_WIDTH
            ):
                trigger = True
                break
    if trigger:
        _json_exact_key_scan(data, label, max_total_keys, max_scanned)


def _json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate key {key!r} in a JSON object.")
        obj[key] = value
    return obj


def _json_constant(name):
    raise ValueError(f"JSON value {name} is not allowed; use null for missing.")


def json_cell_text(value, row_no, column) -> str:
    """Flat JSON value to cell text. Nested objects/arrays are refused:
    a contract column is one value, and silently stringifying structure
    would hide a shape change in the delivery."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if value.bit_length() > 333:
            raise ValueError(
                f"Row {row_no} column {column!r} holds a number too large "
                "to check."
            )
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(
                f"Row {row_no} column {column!r} holds a non-finite number."
            )
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError(
                f"Row {row_no} column {column!r} contains a NUL character."
            )
        return value
    raise ValueError(
        f"Row {row_no} column {column!r} holds a nested "
        f"{'object' if isinstance(value, dict) else 'array'}; only flat "
        "values (text, number, boolean, null) can be checked."
    )


def parse_json_bytes(
    data,
    *,
    max_rows=MAX_ROWS,
    max_scanned=MAX_SCANNED_ROWS,
    max_header=MAX_HEADER,
    max_cells=MAX_CELLS,
    max_text=MAX_TEXT,
):
    """Parse a JSON array of flat objects, or NDJSON (one flat object
    per line), into (header, row dicts, kind) under the same caps as
    authenticated CSV. Keys become columns in first-seen order; a key
    missing from a row is a missing value, like a short CSV row.

    Parsing is incremental (one array element / one line at a time) so
    row, cell, and text caps trip before a 5 MB body of tiny objects
    can materialize into hundreds of thousands of dicts."""
    kind = sniff_json_kind(data)
    if kind is None:
        raise ValueError(
            "That file is not valid JSON. Send a JSON array of objects "
            "or NDJSON (one object per line)."
        )
    label = "JSON" if kind == "json" else "NDJSON"
    text = _json_text(data)
    if len(text) > max_text + 1_000_000:
        # Cell text is capped below; this only bounds decode work. The
        # 5 MB body cap at every entry point is the real bound.
        raise ValueError(f"{label} file is too large to check.")
    # Total keys in an accepted file cannot exceed its cell budget;
    # the slack keeps a cap-size grid from triggering the exact scan.
    key_budget = max_cells if max_cells is not None else max_rows * max_header
    _json_key_precheck(
        data, label, key_budget + MAX_RAW_WIDTH, max_scanned
    )
    decoder = json.JSONDecoder(
        object_pairs_hook=_json_object, parse_constant=_json_constant
    )
    deadline = time.monotonic() + JSON_PARSE_DEADLINE

    def objects():
        if kind == "ndjson":
            scanned = 0
            for line in text.splitlines():
                scanned += 1
                if scanned > max_scanned:
                    raise ValueError(
                        f"NDJSON can have up to {max_scanned:,} scanned "
                        "lines, including blank lines."
                    )
                if not line.strip():
                    continue
                try:
                    value = decoder.decode(line)
                except ValueError as exc:
                    if isinstance(exc, json.JSONDecodeError):
                        raise ValueError(
                            f"Line {scanned} is not valid JSON: {exc.msg}."
                        ) from None
                    if "digits" in str(exc):
                        raise ValueError(
                            f"Line {scanned} holds a number too large "
                            "to check."
                        ) from None
                    raise
                except RecursionError:
                    raise ValueError(
                        f"Line {scanned} is nested too deeply to check."
                    ) from None
                yield value
            return
        # JSON array, decoded one element at a time.
        idx = text.index("[") + 1
        end = len(text)
        scanned = 0
        while True:
            while idx < end and text[idx] in " \t\r\n":
                idx += 1
            if idx < end and text[idx] == "]":
                idx += 1
                break
            if scanned:
                if idx >= end or text[idx] != ",":
                    raise ValueError("That file is not a valid JSON array.")
                idx += 1
                while idx < end and text[idx] in " \t\r\n":
                    idx += 1
            scanned += 1
            if scanned > max_scanned:
                raise ValueError(
                    f"JSON can have up to {max_scanned:,} scanned rows."
                )
            try:
                value, idx = decoder.raw_decode(text, idx)
            except ValueError as exc:
                if isinstance(exc, json.JSONDecodeError):
                    raise ValueError(
                        f"That file is not valid JSON: {exc.msg}."
                    ) from None
                if "digits" in str(exc):
                    raise ValueError(
                        "That JSON file holds a number too large to check."
                    ) from None
                raise
            except RecursionError:
                raise ValueError(
                    "That JSON file is nested too deeply to check."
                ) from None
            yield value
        if text[idx:].strip():
            raise ValueError("Unexpected content after the JSON array.")

    header = []
    seen = set()
    rows = []
    chars = 0
    for row_no, obj in enumerate(objects(), 1):
        if row_no % 512 == 0 and time.monotonic() > deadline:
            raise ValueError(
                f"That {label} file took too long to read. Split it "
                "into smaller files and try again."
            )
        if not isinstance(obj, dict):
            raise ValueError(
                f"Row {row_no} is not a JSON object; every row must be "
                "one flat object."
            )
        if len(obj) > MAX_RAW_WIDTH:
            raise ValueError(
                f"A JSON object can have up to {MAX_RAW_WIDTH:,} keys."
            )
        if len(rows) >= max_rows:
            raise ValueError(f"{label} can have up to {max_rows:,} data rows.")
        row = {}
        for key, value in obj.items():
            name = key.strip()
            if not name:
                raise ValueError(f"Row {row_no} has a key with no name.")
            if name not in seen:
                if len(header) >= max_header:
                    raise ValueError(
                        f"{label} can have up to {max_header} columns."
                    )
                seen.add(name)
                header.append(name)
                chars += len(name)
            if name in row:
                raise ValueError(
                    f"Row {row_no} repeats column {name!r} after trimming "
                    "key whitespace."
                )
            cell = json_cell_text(value, row_no, name)
            if len(cell) > MAX_CELL:
                raise ValueError(
                    f"A {label} cell can have up to {MAX_CELL:,} characters."
                )
            chars += len(cell)
            row[name] = cell
        if chars > max_text:
            raise ValueError(
                f"{label} can have up to {max_text:,} characters of cell text."
            )
        # Final cell count is rows x final header width; checking the
        # running product trips the cap before millions of dict entries
        # materialize from a body of tiny objects.
        if max_cells is not None and (len(rows) + 1) * len(header) > max_cells:
            raise ValueError(
                f"{label} can have up to {max_cells:,} cells, including "
                "missing fields."
            )
        rows.append(row)
    if not header:
        raise ValueError(f"That {label} file has no columns.")
    for row in rows:
        for name in header:
            row.setdefault(name, "")
    return header, rows, kind


def table_to_csv_text(header, rows) -> str:
    """The stored source form of a parsed table. XLSX and JSON runs keep
    this CSV text (not the original file), so re-checks, quotas,
    retention, and the clean/problem downloads behave exactly like a
    CSV run."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(name, "") for name in header])
    return output.getvalue()


def resolve_columns(header, contract):
    """Map each contract column to the header name it arrived under.

    Returns (resolved, conflicts): resolved is {column name: arrived
    header name or None when absent}; conflicts is [(column name,
    [present names])] when the canonical name and an alias (or two
    aliases) are all present, which is ambiguous and reported as an
    error by validate(). Matching is exact and case-sensitive, the
    same rule contract column names have always used; parsers strip
    header whitespace before this point. The canonical name wins for
    value checks when a conflict exists, so results stay deterministic.
    """
    present = set(header or ())
    resolved = {}
    conflicts = []
    for col in (contract or {}).get("columns", []):
        name = col.get("name")
        if not name:
            continue
        candidates = [name, *(col.get("aliases") or [])]
        arrived = [candidate for candidate in candidates if candidate in present]
        if len(arrived) > 1:
            conflicts.append((name, arrived))
        resolved[name] = arrived[0] if arrived else None
    return resolved, conflicts


def content_hash(text) -> str:
    """SHA-256 of a delivery's normalized content, for duplicate flags.

    The hashed form is the canonical CSV serialization of the stored
    source text: header names stripped, blank rows dropped, minimal
    quoting, LF line endings, one trailing newline per row. XLSX and
    JSON deliveries are stored as normalized CSV text already, so the
    same table sent as CSV, XLSX, or JSON hashes identically. Row and
    column order and exact cell text matter; filename, format, quoting
    style, and line-ending style do not.
    """
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    for record in csv_records(text or ""):
        writer.writerow(record)
    return hashlib.sha256(output.getvalue().encode("utf-8")).hexdigest()
