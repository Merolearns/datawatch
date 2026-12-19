"""Text intake for delivered files: encoding decode and delimiter sniffing.

Extracted verbatim from parsers.py (track MH). parsers re-exports
every name here, and engine re-exports them from parsers, so existing
callers are unchanged. Patch text_intake in tests for these names;
patching the parsers or engine copies does not reach leaf-internal
calls (sniff_delimiter reads DELIMITERS from this module).
"""

import csv
import io
import re


DELIMITERS = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}


def decode_text_bytes(data):
    """Decode a delivered text file. Returns (text, encoding label).

    Excel and European client exports arrive as UTF-16 with a BOM,
    UTF-8 with or without a BOM, or Windows-1252 (smart quotes and
    accented names). UTF-8 is tried strictly first; Windows-1252 is
    the fallback only when UTF-8 fails, and its undefined bytes still
    refuse. Binary garbage is refused with a plain error instead of
    being decoded into mojibake that would validate as data.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            raise ValueError(
                "That file does not look like text. Save it as UTF-8 "
                "or UTF-16 CSV and try again."
            ) from None
        label = "UTF-16"
    else:
        try:
            text = data.decode("utf-8-sig")
            label = "UTF-8"
        except UnicodeDecodeError:
            try:
                text = data.decode("cp1252")
                # A fallback guess: other single-byte encodings
                # decode to plausible mojibake, so say assumed.
                label = "Windows-1252 (assumed)"
            except UnicodeDecodeError:
                raise ValueError(
                    "Could not read the file's text encoding. "
                    "Save it as UTF-8 CSV and try again."
                ) from None
    # NUL and other controls (tab and line breaks aside) anywhere in
    # the file mean this is not a text delivery, whatever it decoded
    # as. The scan covers the full text; a clean header must not
    # smuggle binary past it.
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ValueError(
            "That file does not look like text. Save it as UTF-8 "
            "or UTF-16 CSV and try again."
        )
    return text, label


def sniff_delimiter(text):
    """Pick the delimiter the header line actually uses.

    Each candidate parses the first lines quote-aware; the winner has
    more than one header field and consistent field counts across
    rows. Comma wins ties and single-column files, so a comma file
    whose values contain semicolons or tabs stays comma. A declared
    CSV content type never forces comma: the header decides.
    """
    if not text.strip():
        return ","
    # Records, not physical lines: a quoted field with embedded
    # newlines is one record. The sample is bounded; header evidence
    # lives at the top of the file.
    sample = text.lstrip("\ufeff")[:262_144]
    best, best_score = ",", None
    for delimiter in DELIMITERS:
        try:
            counts = []
            for row in csv.reader(io.StringIO(sample), delimiter=delimiter):
                if row:
                    counts.append(len(row))
                if len(counts) >= 20:
                    break
        except csv.Error:
            continue
        if not counts or counts[0] < 2:
            continue
        consistent = sum(1 for count in counts if count == counts[0])
        # Header width first, then row consistency; comma is tried
        # first and only a strictly better score replaces it.
        score = (consistent, counts[0])
        if best_score is None or score > best_score:
            best, best_score = delimiter, score
    return best
