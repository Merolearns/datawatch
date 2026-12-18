"""JSON key-count pre-scan abuse guard.

Extracted verbatim from json_parsers.py (track KO). json_parsers
re-exports every name here so existing callers are unchanged.
Shared parser caps are read dynamically through parser_caps; patch
parser_caps and this module (for the JSON pre-scan constants) in
tests, not json_parsers, for leaf-internal calls.
"""

import re

import parser_caps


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
