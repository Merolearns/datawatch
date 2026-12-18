"""XLSX delivery parsing: zip budget, first-sheet reads, cell text.

Extracted verbatim from parsers.py (track IW). parsers re-exports
every name here, including the XLSX cap constants, so existing
callers are unchanged. Shared caps are read dynamically through
parser_caps; patch xlsx_parsers in tests for the XLSX constants.
"""

import datetime
import io
import time
import zipfile
from contextlib import contextmanager

import parser_caps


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
            if scanned > parser_caps.MAX_SCANNED_ROWS:
                raise ValueError(
                    f"XLSX can have up to {parser_caps.MAX_SCANNED_ROWS:,} scanned rows, "
                    "including the header and blank rows."
                )
            if len(raw) > parser_caps.MAX_RAW_WIDTH:
                raise ValueError(
                    f"A raw XLSX row can have up to {parser_caps.MAX_RAW_WIDTH:,} fields."
                )
            values = [xlsx_cell_text(v) for v in raw]
            for value in values:
                if len(value) > parser_caps.MAX_CELL:
                    raise ValueError(
                        f"An XLSX cell can have up to {parser_caps.MAX_CELL:,} characters."
                    )
                if "\x00" in value:
                    raise ValueError("An XLSX cell contains a NUL character.")
                chars += len(value)
            if chars > parser_caps.MAX_TEXT:
                raise ValueError(
                    f"XLSX can have up to {parser_caps.MAX_TEXT:,} characters of cell text."
                )
            if header is None:
                while values and not values[-1]:
                    values.pop()
                if not values:
                    continue
                if len(values) > parser_caps.MAX_HEADER:
                    raise ValueError(
                        f"XLSX can have up to {parser_caps.MAX_HEADER} header columns."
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
            if len(rows) >= parser_caps.MAX_ROWS:
                raise ValueError(f"XLSX can have up to {parser_caps.MAX_ROWS:,} data rows.")
            width = len(header)
            if any(values[width:]):
                last = max(i for i, v in enumerate(values) if v) + 1
                raise ValueError(
                    f"Data row {len(rows) + 1} has {last} fields but the "
                    f"header has {width}. Add header names for the extra "
                    "values or remove them."
                )
            cells += width
            if cells > parser_caps.MAX_CELLS:
                raise ValueError(
                    f"XLSX can have up to {parser_caps.MAX_CELLS:,} cells, including "
                    "missing fields."
                )
            padded = (values + [""] * width)[:width]
            rows.append(dict(zip(header, padded)))
    if header is None:
        raise ValueError("That XLSX file is empty (first sheet).")
    return header, rows
