"""Delivery file parsers: CSV, delimited text, XLSX, and JSON.

Extracted verbatim from engine.py (track ER). engine re-exports every
name here, including the parser cap constants, so existing callers are
unchanged. Shared caps live in parser_caps and are read dynamically
through that module (track HB); patch parser_caps in tests. JSON
parsing lives in json_parsers and XLSX parsing in
xlsx_parsers; both are re-exported here.
"""

import csv
import hashlib
import io
import re

import parser_caps
from json_parsers import (  # noqa: F401
    JSON_CONTENT_TYPES,
    JSON_PARSE_DEADLINE,
    JSON_PRECHECK_MIN_BYTES,
    JSON_SEGMENT_TRIGGER,
    _JSON_TOKEN_RE,
    _json_constant,
    _json_exact_key_scan,
    _json_key_precheck,
    _json_object,
    _json_text,
    json_cell_text,
    parse_json_bytes,
    sniff_json_kind,
)
from xlsx_parsers import (  # noqa: F401
    XLSX_CONTENT_TYPE,
    XLSX_MAX_ENTRIES,
    XLSX_MAX_UNCOMPRESSED,
    XLSX_PARSE_DEADLINE,
    check_xlsx_zip,
    is_xlsx_bytes,
    parse_xlsx_bytes,
    xlsx_cell_text,
    xlsx_sheet,
)
from parser_caps import (  # noqa: F401
    MAX_CELL,
    MAX_CELLS,
    MAX_HEADER,
    MAX_RAW_WIDTH,
    MAX_ROWS,
    MAX_SCANNED_ROWS,
    MAX_TEXT,
)


DELIMITERS = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}


def csv_records(text, delimiter=","):
    """Yield the header and numbered data records using DictReader semantics."""
    if text is None:
        return
    if len(text) > parser_caps.MAX_TEXT:
        raise ValueError(f"CSV can have up to {parser_caps.MAX_TEXT:,} text characters.")
    if not text.strip():
        return
    width = cells = chars = rows = 0
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
    for scanned, raw in enumerate(reader, 1):
        if scanned > parser_caps.MAX_SCANNED_ROWS:
            raise ValueError(f"CSV can have up to {parser_caps.MAX_SCANNED_ROWS:,} scanned rows, including the header and blank rows.")
        if len(raw) > parser_caps.MAX_RAW_WIDTH:
            raise ValueError(f"A raw CSV row can have up to {parser_caps.MAX_RAW_WIDTH:,} fields.")
        for value in raw:
            if len(value) > parser_caps.MAX_CELL:
                raise ValueError(f"A CSV cell can have up to {parser_caps.MAX_CELL:,} characters.")
            chars += len(value)
        if chars > parser_caps.MAX_TEXT:
            raise ValueError(f"CSV can have up to {parser_caps.MAX_TEXT:,} characters of cell text.")
        if scanned == 1:
            width = len(raw)
            if width > parser_caps.MAX_HEADER:
                raise ValueError(f"CSV can have up to {parser_caps.MAX_HEADER} header columns.")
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
            if rows > parser_caps.MAX_ROWS:
                raise ValueError(f"CSV can have up to {parser_caps.MAX_ROWS:,} data rows.")
            if cells > parser_caps.MAX_CELLS:
                raise ValueError(f"CSV can have up to {parser_caps.MAX_CELLS:,} cells, including missing and extra fields.")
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
