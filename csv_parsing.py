"""CSV and delimited-text record parsing.

Extracted from parsers (track RL). parsers re-exports every name
here, and engine re-exports them onward, so existing callers are
unchanged. Shared caps live in parser_caps and are read dynamically
through that module, exactly as before; patch parser_caps in tests.
Delimiter sniffing lives in text_intake and decimal-comma handling
in decimal_commas; this leaf binds those names from their canonical
homes, the same objects parsers re-exports. Patch csv_parsing for
these bodies: patching the parsers attribute of the same name does
not reach calls made from inside this leaf, while the resident
parsers caller of csv_records (content_hash) resolves the parsers
binding.
"""

import csv
import io
import re

import parser_caps
from text_intake import DELIMITERS, sniff_delimiter  # noqa: F401
from decimal_commas import decimal_comma_columns, normalize_decimal_commas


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
