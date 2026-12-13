"""Minimal PDF text extraction for the rendered proof (track AT).

Chromium print-to-PDF output uses Type0/CID fonts: glyph codes in
content streams only become text through each font's ToUnicode
CMap. This module parses just enough PDF to recover that text
with the standard library alone, so the CI gate can assert on
Chromium PDF text without poppler or a new dependency:

- indirect objects and FlateDecode streams,
- font name to ToUnicode CMap through page resources,
- Tj / TJ text-showing operators with Tf font switches.

It is a proof tool, not a general PDF reader: no object streams,
no xref streams, no encrypted files, and layout is approximated
(chunks inside one BT block join directly, BT blocks join with a
space). Callers normalize whitespace before asserting.
"""

import re
import zlib

_OBJ = re.compile(rb"(\d+)\s+\d+\s+obj\b(.*?)\bendobj\b", re.S)
_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)
_FONT_REF = re.compile(rb"/(F\w+)\s+(\d+)\s+\d+\s+R")
_TO_UNICODE = re.compile(rb"/ToUnicode\s+(\d+)\s+\d+\s+R")
_CONTENTS = re.compile(rb"/Contents\s+(\d+)\s+\d+\s+R")
_CONTENTS_ARRAY = re.compile(rb"/Contents\s*\[([^\]]*)\]")
_REF = re.compile(rb"(\d+)\s+\d+\s+R")
_BFCHAR = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_BFRANGE = re.compile(
    rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_TOKEN = re.compile(
    rb"/(F\w+)\s+[\d.]+\s+Tf"          # font switch
    rb"|<([0-9A-Fa-f\s]+)>\s*Tj"       # hex string show
    rb"|\[(.*?)\]\s*TJ"                # array show
    rb"|\b(BT|ET)\b",                  # text block bounds
    re.S)
_HEX_IN_ARRAY = re.compile(rb"<([0-9A-Fa-f\s]+)>")


def _objects(data):
    return {int(num): body for num, body in _OBJ.findall(data)}


def _stream(body):
    match = _STREAM.search(body)
    if not match:
        return b""
    raw = match.group(1)
    if b"FlateDecode" in body:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return b""
    return raw


def _decode_utf16be(hex_bytes):
    raw = bytes.fromhex(hex_bytes.decode("ascii"))
    if len(raw) % 2:
        raw = b"\x00" + raw
    return raw.decode("utf-16-be", "replace")


def _cmap(body):
    """Parse a ToUnicode CMap stream into {code: text}."""
    text = _stream(body)
    mapping = {}
    for section in re.findall(
            rb"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in _BFCHAR.findall(section):
            mapping[int(src, 16)] = _decode_utf16be(dst)
    for section in re.findall(
            rb"beginbfrange(.*?)endbfrange", text, re.S):
        for lo, hi, dst in _BFRANGE.findall(section):
            start, end = int(lo, 16), int(hi, 16)
            base = _decode_utf16be(dst)
            if len(base) != 1:
                continue
            for code in range(start, end + 1):
                mapping[code] = chr(ord(base) + code - start)
    return mapping


def _decode_codes(hex_text, cmap):
    """Decode a hex glyph string through a ToUnicode map.

    Chromium CID codes are two bytes; single-byte codes are the
    fallback for simple fonts without a two-byte match.
    """
    digits = re.sub(rb"\s+", b"", hex_text)
    if len(digits) % 2:
        digits = b"0" + digits
    raw = bytes.fromhex(digits.decode("ascii"))
    out = []
    i = 0
    while i < len(raw):
        if i + 1 < len(raw):
            code = (raw[i] << 8) | raw[i + 1]
            if code in cmap:
                out.append(cmap[code])
                i += 2
                continue
        out.append(cmap.get(raw[i], ""))
        i += 1
    return "".join(out)


def extract_text(data):
    """Extract text from PDF bytes; pages separated by form feeds."""
    objects = _objects(data)
    cmaps = {}
    for num, body in objects.items():
        ref = _TO_UNICODE.search(body)
        if ref and int(ref.group(1)) in objects:
            cmaps[num] = _cmap(objects[int(ref.group(1))])
    pages = []
    for _num, body in sorted(objects.items()):
        if not re.search(rb"/Type\s*/Page(?![a-zA-Z])", body):
            continue
        fonts = {name.decode(): cmaps.get(int(ref), {})
                 for name, ref in _FONT_REF.findall(body)}
        contents = []
        single = _CONTENTS.search(body)
        if single:
            contents.append(int(single.group(1)))
        array = _CONTENTS_ARRAY.search(body)
        if array:
            contents.extend(int(ref)
                            for ref in _REF.findall(array.group(1)))
        chunks = []
        current = {}
        for ref in contents:
            stream = _stream(objects.get(ref, b""))
            for match in _TOKEN.finditer(stream):
                font, hex_show, array_show, bound = match.groups()
                if font:
                    current = fonts.get(font.decode(), {})
                elif hex_show is not None:
                    chunks.append(_decode_codes(hex_show, current))
                elif array_show is not None:
                    for part in _HEX_IN_ARRAY.findall(array_show):
                        chunks.append(_decode_codes(part, current))
                elif bound == b"ET":
                    chunks.append(" ")
        pages.append("".join(chunks))
    return "\f".join(pages)
