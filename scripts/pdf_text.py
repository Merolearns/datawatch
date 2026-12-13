"""Minimal PDF text extraction for the rendered proof (track AT).

Chromium print-to-PDF output uses Type0/CID fonts: glyph codes in
content streams only become text through each font's ToUnicode
CMap. This module parses just enough PDF to recover that text
with the standard library alone, so the CI gate can assert on
Chromium PDF text without poppler or a new dependency:

- indirect objects and FlateDecode streams,
- font name to ToUnicode CMap through page resources,
- Tj / TJ text-showing operators with Tf font switches.

Track AV adds extract_positions: the same text runs with their
page coordinates, tracking the q/Q graphics-state stack, cm
transforms, and Tm/Td text positioning, so the proof can assert
identity text is not merely present in the file but placed
inside the page box. Coordinates are PDF points in the page's
default user space (origin bottom-left of the MediaBox).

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
    rb"/([^\s/<>\[\]()]+)\s+[\d.]+\s+Tf"  # font switch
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


def _page_fonts(body, cmaps):
    """Font resource name to ToUnicode map for one page object.

    Chromium names fonts /F4 and friends; WeasyPrint uses subset
    tags like /SDIUIR. Parse the /Font dictionary when present so
    any name works, and fall back to /F-prefixed refs.
    """
    fonts = {}
    font_dict = re.search(rb"/Font\s*<<(.*?)>>", body, re.S)
    refs = []
    if font_dict:
        refs = re.findall(rb"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R",
                          font_dict.group(1))
    if not refs:
        refs = _FONT_REF.findall(body)
    for name, ref in refs:
        fonts[name.decode()] = cmaps.get(int(ref), {})
    return fonts


def _cmaps(objects):
    cmaps = {}
    for num, body in objects.items():
        ref = _TO_UNICODE.search(body)
        if ref and int(ref.group(1)) in objects:
            cmaps[num] = _cmap(objects[int(ref.group(1))])
    return cmaps


def _page_bodies(objects):
    for _num, body in sorted(objects.items()):
        if re.search(rb"/Type\s*/Page(?![a-zA-Z])", body):
            yield body


def _contents_refs(body):
    contents = []
    single = _CONTENTS.search(body)
    if single:
        contents.append(int(single.group(1)))
    array = _CONTENTS_ARRAY.search(body)
    if array:
        contents.extend(int(ref)
                        for ref in _REF.findall(array.group(1)))
    return contents


def extract_text(data):
    """Extract text from PDF bytes; pages separated by form feeds."""
    objects = _objects(data)
    cmaps = _cmaps(objects)
    pages = []
    for body in _page_bodies(objects):
        fonts = _page_fonts(body, cmaps)
        chunks = []
        current = {}
        for ref in _contents_refs(body):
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


_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_MEDIABOX = re.compile(
    rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+"
    rb"([-\d.]+)\s+([-\d.]+)\s*\]")
# Content-stream tokens: hex strings, literal strings, names,
# numbers, and operator words. Arrays are handled by tracking
# bracket depth over the token stream.
_CONTENT_TOKEN = re.compile(
    rb"<([0-9A-Fa-f\s]*)>"                 # hex string
    rb"|\((?:\\.|[^\\()])*\)"              # literal string
    rb"|/([^\s/<>\[\]()]+)"               # name
    rb"|([+-]?(?:\d+\.?\d*|\.\d+))"        # number
    rb"|(\[|\])"                           # array bounds
    rb"|([A-Za-z'\"*]{1,3})(?![A-Za-z])"   # operator
)


def _compose(outer, inner):
    """Matrix applying inner first, then outer."""
    a1, b1, c1, d1, e1, f1 = outer
    a2, b2, c2, d2, e2, f2 = inner
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply(matrix, x, y):
    a, b, c, d, e, f = matrix
    return (a * x + c * y + e, b * x + d * y + f)


def _literal_text(token):
    """Decode a PDF literal string token to text (latin-1)."""
    body = token[1:-1]
    body = re.sub(rb"\\([nrtbf()\\])",
                  lambda m: {b"n": b"\n", b"r": b"\r", b"t": b"\t",
                             b"b": b"\b", b"f": b"\f"}.get(
                                 m.group(1), m.group(1)),
                  body)
    return body.decode("latin-1", "replace")


def extract_positions(data):
    """Text runs with page coordinates, one entry per page.

    Returns [{"mediabox": [x0, y0, x1, y1] or None,
              "runs": [{"text": str, "x": float, "y": float}]}].
    A run's position is its text-matrix origin transformed by
    the current transformation matrix. Glyph advance after a
    show operator is not modeled: engines that place each chunk
    with Tm or Td (Chromium does) position every run exactly,
    while a chunk shown immediately after another without
    repositioning inherits the previous origin.
    """
    objects = _objects(data)
    cmaps = _cmaps(objects)
    fallback_box = None
    match = _MEDIABOX.search(data)
    if match:
        fallback_box = [float(v) for v in match.groups()]
    pages = []
    for body in _page_bodies(objects):
        fonts = _page_fonts(body, cmaps)
        # Viewers and printers honor CropBox over MediaBox.
        box_match = (re.search(
            rb"/CropBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+"
            rb"([-\d.]+)\s+([-\d.]+)\s*\]", body)
            or _MEDIABOX.search(body))
        mediabox = ([float(v) for v in box_match.groups()]
                    if box_match else fallback_box)
        runs = []
        for ref in _contents_refs(body):
            stream = _stream(objects.get(ref, b""))
            _position_runs(stream, fonts, runs)
        pages.append({"mediabox": mediabox, "runs": runs})
    return pages


def _position_runs(stream, fonts, runs):
    ctm = _IDENTITY
    stack = []
    text_matrix = _IDENTITY
    line_matrix = _IDENTITY
    current = {}
    operands = []        # numbers, names, strings since last operator
    array = None         # list while inside [ ... ]
    for match in _CONTENT_TOKEN.finditer(stream):
        hex_show, name, number, bracket, operator = match.groups()
        if bracket == b"[":
            array = []
            continue
        if bracket == b"]":
            operands.append(("array", array or []))
            array = None
            continue
        if hex_show is not None:
            item = ("hex", hex_show)
        elif name is not None:
            item = ("name", name.decode())
        elif number is not None:
            item = ("num", float(number))
        elif operator is None:
            item = ("literal", _literal_text(match.group(0)))
        else:
            item = None
        if item is not None:
            (array if array is not None else operands).append(item)
            continue
        op = operator.decode()
        nums = [value for kind, value in operands if kind == "num"]
        if op == "q":
            stack.append(ctm)
        elif op == "Q":
            ctm = stack.pop() if stack else _IDENTITY
        elif op == "cm" and len(nums) >= 6:
            ctm = _compose(ctm, tuple(nums[-6:]))
        elif op == "BT":
            text_matrix = line_matrix = _IDENTITY
        elif op == "Tm" and len(nums) >= 6:
            text_matrix = line_matrix = tuple(nums[-6:])
        elif op in ("Td", "TD") and len(nums) >= 2:
            shift = (1.0, 0.0, 0.0, 1.0, nums[-2], nums[-1])
            line_matrix = _compose(line_matrix, shift)
            text_matrix = line_matrix
        elif op == "Tf":
            names = [value for kind, value in operands
                     if kind == "name"]
            if names:
                current = fonts.get(names[-1], {})
        elif op in ("Tj", "TJ", "'", '"'):
            texts = []
            for kind, value in operands:
                if kind == "hex":
                    texts.append(_decode_codes(value, current))
                elif kind == "literal":
                    texts.append(value)
                elif kind == "array":
                    for sub_kind, sub_value in value:
                        if sub_kind == "hex":
                            texts.append(
                                _decode_codes(sub_value, current))
                        elif sub_kind == "literal":
                            texts.append(sub_value)
            text = "".join(texts)
            if text:
                x, y = _apply(ctm, *_apply(text_matrix, 0.0, 0.0))
                runs.append({"text": text, "x": round(x, 2),
                             "y": round(y, 2)})
        operands = []
