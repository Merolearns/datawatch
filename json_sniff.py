"""JSON content sniffing: text decode and kind detection.

Extracted verbatim from json_parsers.py (track QN). json_parsers
re-exports both names here so existing callers are unchanged, and
parse_json_bytes resolves sniff_json_kind and _json_text through
json_parsers module globals, so patching them on json_parsers still
intercepts the parse path. Inside this leaf, sniff_json_kind calls
this module's own _json_text; patch json_sniff for leaf-internal
behavior.
"""

import json

from json_key_precheck import JSON_PRECHECK_MIN_BYTES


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
