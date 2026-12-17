"""JSON and NDJSON delivery parsing.

Extracted verbatim from parsers.py (track HB). parsers re-exports
every name here so existing callers are unchanged. Shared parser
caps live in parser_caps and are read dynamically through that
module; patch parser_caps (and this module for the JSON constants)
in tests, not parsers.
"""

import json
import math
import re
import time

import parser_caps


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
                if stack[-1] > parser_caps.MAX_RAW_WIDTH:
                    raise ValueError(
                        f"A JSON object can have up to "
                        f"{parser_caps.MAX_RAW_WIDTH:,} keys."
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
            if len(chunk) > 4096 and chunk.count(b'":') > parser_caps.MAX_RAW_WIDTH:
                trigger = True
                break
            if (
                len(chunk) > JSON_SEGMENT_TRIGGER
                and chunk.count(b":") > parser_caps.MAX_RAW_WIDTH
            ):
                trigger = True
                break
    if not trigger:
        for segment in data.split(b"{"):
            if (
                len(segment) > JSON_SEGMENT_TRIGGER
                and segment.count(b":") > parser_caps.MAX_RAW_WIDTH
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
