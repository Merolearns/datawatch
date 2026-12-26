"""JSON and NDJSON delivery parsing.

Extracted verbatim from parsers.py (track HB). parsers re-exports
every name here so existing callers are unchanged. Shared parser
caps live in parser_caps and are read dynamically through that
module; patch parser_caps (and this module for the JSON constants)
in tests, not parsers. Flat value conversion (the duplicate-key
object hook, the constant hook, and cell text) lives in
json_cell_values (track OR); re-exported here. Content sniffing
(the text decode and the kind detection) lives in json_sniff
(track QN); re-exported here. The incremental element iterator
lives in json_object_stream (track TD); re-exported here.
"""

import json
import time

import parser_caps
from json_cell_values import (  # noqa: F401
    _json_constant,
    _json_object,
    json_cell_text,
)
from json_key_precheck import (  # noqa: F401
    JSON_PRECHECK_MIN_BYTES,
    JSON_SEGMENT_TRIGGER,
    _JSON_TOKEN_RE,
    _json_exact_key_scan,
    _json_key_precheck,
)
from json_sniff import _json_text, sniff_json_kind  # noqa: F401
from json_object_stream import iter_json_objects  # noqa: F401


JSON_CONTENT_TYPES = frozenset(
    ("application/json", "application/x-ndjson", "application/ndjson")
)
# Same wall-clock bound as XLSX: one delivery must not hold a validation
# slot (or the scheduler thread) for minutes.
JSON_PARSE_DEADLINE = 60  # seconds
# Delimiters the shared text parser can sniff. Comma is the stored form;
# semicolon, tab, and pipe deliveries are normalized to comma CSV.


def parse_json_bytes(
    data,
    *,
    max_rows=parser_caps.MAX_ROWS,
    max_scanned=parser_caps.MAX_SCANNED_ROWS,
    max_header=parser_caps.MAX_HEADER,
    max_cells=parser_caps.MAX_CELLS,
    max_text=parser_caps.MAX_TEXT,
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
        data, label, key_budget + parser_caps.MAX_RAW_WIDTH, max_scanned
    )
    decoder = json.JSONDecoder(
        object_pairs_hook=_json_object, parse_constant=_json_constant
    )
    deadline = time.monotonic() + JSON_PARSE_DEADLINE

    header = []
    seen = set()
    rows = []
    chars = 0
    for row_no, obj in enumerate(
        iter_json_objects(kind, text, decoder, max_scanned), 1
    ):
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
        if len(obj) > parser_caps.MAX_RAW_WIDTH:
            raise ValueError(
                f"A JSON object can have up to {parser_caps.MAX_RAW_WIDTH:,} keys."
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
            if len(cell) > parser_caps.MAX_CELL:
                raise ValueError(
                    f"A {label} cell can have up to {parser_caps.MAX_CELL:,} characters."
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
