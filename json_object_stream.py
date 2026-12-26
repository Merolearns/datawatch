"""Incremental JSON and NDJSON object iteration.

Extracted verbatim from json_parsers.py (track TD): the element
iterator that used to be the nested ``objects`` closure inside
``parse_json_bytes``. It yields one decoded value at a time (one
array element, or one NDJSON line) so row, cell, and text caps in
the caller trip before a large body materializes. The decoder is
built by the caller from the json_parsers module globals, so
patching ``json_parsers._json_object`` or
``json_parsers._json_constant`` still governs decoding. Patch this
module for the iteration bodies themselves.
"""

import json


def iter_json_objects(kind, text, decoder, max_scanned):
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
