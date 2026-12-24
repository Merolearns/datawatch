"""Free checker file parsing: caps, table shaping, and format readers.

Extracted from checker.py (track GS). Patch targets for the caps live
here now; the table shaping and the CSV/XLSX readers moved to
checker_table (track PU), which resolves the caps and CheckError
through this module at call time. checker re-exports every name
identically, so checker.read_upload and friends keep working for
existing callers.
"""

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

from checker_table import (  # noqa: E402,F401  (re-exported)
    _cell,
    _table,
    read_csv,
    read_xlsx,
)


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
