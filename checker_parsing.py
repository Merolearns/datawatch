"""Free checker file parsing: caps, table shaping, and format readers.

Extracted from checker.py (track GS). Patch targets for the caps and
readers live here now; checker re-exports every name identically, so
checker.read_upload and friends keep working for existing callers.
"""

import csv
import datetime
import io
import os

import engine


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
DELIMITERS = engine.DELIMITERS


class CheckError(ValueError):
    pass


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
