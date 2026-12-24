"""Checker table shaping and the CSV/XLSX readers.

Extracted from checker_parsing.py (track PU). The caps and CheckError
stay in checker_parsing, which is their canonical home and the patch
target for the caps; the functions here resolve them through the
checker_parsing module object at call time, so patching
checker_parsing.MAX_ROWS and friends governs this code exactly as it
did before the split. checker_parsing re-exports every name moved
here identically, and checker re-exports them from checker_parsing,
so existing callers keep working.

Patch targets: patch checker_parsing for the caps and CheckError,
and this module for the reader and table bodies themselves. In
particular, patching checker_parsing._table or checker_parsing._cell
does not reach the readers here; patch checker_table._table or
checker_table._cell instead.
"""

import csv
import datetime
import io

import engine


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
    CheckError = _parsing.CheckError
    MAX_ROWS = _parsing.MAX_ROWS
    MAX_SCANNED_ROWS = _parsing.MAX_SCANNED_ROWS
    MAX_COLUMNS = _parsing.MAX_COLUMNS
    MAX_TEXT_CHARS = _parsing.MAX_TEXT_CHARS
    MAX_RAW_WIDTH = _parsing.MAX_RAW_WIDTH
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
    CheckError = _parsing.CheckError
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
    info = f"Encoding {encoding}, {_parsing.DELIMITERS[delimiter]}-delimited"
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
    CheckError = _parsing.CheckError
    try:
        with engine.xlsx_sheet(data) as (title, raw_rows):
            header, rows = _table(raw_rows, authenticated=authenticated)
    except CheckError:
        raise
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    return header, rows, f'Sheet "{title}" (first sheet only)'


# Resolved through the module object at call time (see the module
# docstring). This import sits after the function definitions so that
# importing this leaf first still lets checker_parsing finish its own
# initialization, which re-exports the names defined above. The
# placement is deliberate and load-bearing: do not move it to the top
# of the file and do not let an import sorter reorder it.
import checker_parsing as _parsing  # noqa: E402
