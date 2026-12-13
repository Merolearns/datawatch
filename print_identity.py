"""Print identity: verification codes and a minimal QR encoder.

The verification code lets a reader match a printed report to the
run page it came from. It is derived only from the run id and the
score, both already printed on the report, so it is a matching
aid, not a secret and not proof that a report is genuine.

The QR encoder is deliberately small: byte mode, error correction
level M, versions 1 to 10 (up to 213 bytes, far beyond a share
URL). It exists so printed share pages can carry a scannable link
with no external service and no new dependency. Output is an
inline SVG path; colors come from CSS tokens so forced-colors
and print remaps keep applying.
"""

import base64
import hashlib

# Error correction level M block table, versions 1-10:
# version -> (error codewords per block,
#             [(block count, data codewords per block), ...])
_BLOCKS_M = {
    1: (10, [(1, 16)]),
    2: (16, [(1, 28)]),
    3: (26, [(1, 44)]),
    4: (18, [(2, 32)]),
    5: (24, [(2, 43)]),
    6: (16, [(4, 27)]),
    7: (18, [(4, 31)]),
    8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}

_ALIGNMENT = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

_REMAINDER_BITS = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0,
                   9: 0, 10: 0}

# 18-bit version information strings for versions 7-10.
_VERSION_INFO = {7: 0x07C94, 8: 0x085BC, 9: 0x09A99, 10: 0x0A4D3}

MAX_QR_BYTES = 213


def verification_code(run_id, score, dataset_name="",
                      contract_version=None, created_at=""):
    """Short deterministic code matching a printout to its run.

    Binds every identity field printed beside it, so altering
    the dataset, contract version, date, or score on paper
    breaks the match. It is still computable from public
    fields: a matching aid, never a signature.
    """
    material = "|".join([
        "datawatch-run", str(int(run_id)), f"{float(score):.1f}",
        str(dataset_name), str(contract_version or ""),
        str(created_at),
    ])
    digest = hashlib.sha256(material.encode()).digest()
    body = base64.b32encode(digest).decode("ascii")[:8]
    return f"DW-{body[:4]}-{body[4:]}"


# --- Galois field arithmetic over GF(256), primitive 0x11d ---

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree):
    poly = [1]
    for i in range(degree):
        poly = _poly_mul(poly, [1, _EXP[i]])
    return poly


def _poly_mul(p, q):
    out = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        for j, b in enumerate(q):
            out[i + j] ^= _gf_mul(a, b)
    return out


def _rs_remainder(data, degree):
    gen = _rs_generator(degree)
    out = [0] * degree
    for byte in data:
        factor = byte ^ out.pop(0)
        out.append(0)
        if factor:
            for i in range(degree):
                out[i] ^= _gf_mul(gen[i + 1], factor)
    return out


def _data_codewords(payload, version):
    ec_len, groups = _BLOCKS_M[version]
    total_data = sum(count * size for count, size in groups)
    bits = []

    def put(value, length):
        for i in range(length - 1, -1, -1):
            bits.append((value >> i) & 1)

    put(0b0100, 4)  # byte mode
    put(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        put(byte, 8)
    capacity = total_data * 8
    put(0, min(4, capacity - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    codewords = []
    for i in range(0, len(bits), 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        codewords.append(byte)
    pad = [0xEC, 0x11]
    i = 0
    while len(codewords) < total_data:
        codewords.append(pad[i % 2])
        i += 1
    # Split into blocks, compute error correction, interleave.
    blocks = []
    offset = 0
    for count, size in groups:
        for _ in range(count):
            block = codewords[offset:offset + size]
            offset += size
            blocks.append((block, _rs_remainder(block, ec_len)))
    out = []
    for i in range(max(len(b[0]) for b in blocks)):
        for data, _ec in blocks:
            if i < len(data):
                out.append(data[i])
    for i in range(ec_len):
        for _data, ec in blocks:
            out.append(ec[i])
    return out


def _pick_version(payload_len):
    for version in range(1, 11):
        _ec, groups = _BLOCKS_M[version]
        total_data = sum(count * size for count, size in groups)
        header = 4 + (8 if version <= 9 else 16)
        if header + payload_len * 8 <= total_data * 8:
            return version
    raise ValueError("payload too long for QR versions 1-10 at level M")


def _base_matrix(version):
    size = version * 4 + 17
    modules = [[None] * size for _ in range(size)]

    def set_module(x, y, dark):
        if 0 <= x < size and 0 <= y < size:
            modules[y][x] = bool(dark)

    # Timing patterns.
    for i in range(size):
        set_module(i, 6, i % 2 == 0)
        set_module(6, i, i % 2 == 0)
    # Finder patterns with separators.
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                set_module(cx + dx, cy + dy, dist != 2 and dist != 4)
    # Alignment patterns.
    centers = _ALIGNMENT[version]
    for cy in centers:
        for cx in centers:
            # Skip only the three finder corners; alignment
            # patterns on the timing lines are still drawn.
            if centers and (cx, cy) in (
                    (centers[0], centers[0]),
                    (centers[0], centers[-1]),
                    (centers[-1], centers[0])):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    set_module(cx + dx, cy + dy,
                               max(abs(dx), abs(dy)) != 1)
    # Reserve format information areas (filled per mask later).
    for i in range(9):
        if modules[8][i] is None:
            modules[8][i] = False
        if modules[i][8] is None:
            modules[i][8] = False
    for i in range(8):
        modules[8][size - 1 - i] = False
        modules[size - 1 - i][8] = False
    modules[size - 8][8] = True  # dark module
    # Version information.
    if version >= 7:
        info = _VERSION_INFO[version]
        for i in range(18):
            bit = (info >> i) & 1 == 1
            modules[i // 3][size - 11 + i % 3] = bit
            modules[size - 11 + i % 3][i // 3] = bit
    return modules


def _place_data(modules, codewords, version):
    size = len(modules)
    bits = []
    for byte in codewords:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    bits.extend([0] * _REMAINDER_BITS[version])
    i = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (col, col - 1):
                if modules[row][c] is None:
                    modules[row][c] = bool(bits[i]) if i < len(bits) \
                        else False
                    i += 1
        upward = not upward
        col -= 2
    return modules


_MASKS = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]


def _format_bits(mask):
    # Level M indicator bits are 00; 5 data bits, 10 BCH bits,
    # XOR mask 0x5412.
    data = mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | (rem & 0x3FF)) ^ 0x5412


def _apply_format(modules, mask):
    size = len(modules)
    bits = _format_bits(mask)

    def bit(i):
        return (bits >> i) & 1 == 1

    for i in range(6):
        modules[i][8] = bit(i)
    modules[7][8] = bit(6)
    modules[8][8] = bit(7)
    modules[8][7] = bit(8)
    for i in range(9, 15):
        modules[8][14 - i] = bit(i)
    for i in range(8):
        modules[8][size - 1 - i] = bit(i)
    for i in range(8, 15):
        modules[size - 15 + i][8] = bit(i)
    modules[size - 8][8] = True
    return modules


def _penalty(modules):
    size = len(modules)
    score = 0
    lines = list(modules) + [[modules[r][c] for r in range(size)]
                              for c in range(size)]
    # Rule 1: runs of five or more same-color modules.
    for line in lines:
        run_color = line[0]
        run_len = 1
        for cell in line[1:]:
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    # Rule 2: 2x2 blocks of one color.
    for r in range(size - 1):
        for c in range(size - 1):
            if modules[r][c] == modules[r][c + 1] == \
                    modules[r + 1][c] == modules[r + 1][c + 1]:
                score += 3
    # Rule 3: finder-like patterns with a four-module light run.
    pattern_a = [True, False, True, True, True, False, True,
                 False, False, False, False]
    pattern_b = list(reversed(pattern_a))
    for line in lines:
        for i in range(size - 10):
            window = line[i:i + 11]
            if window == pattern_a or window == pattern_b:
                score += 40
    # Rule 4: deviation from a 50 percent dark ratio.
    dark = sum(sum(1 for cell in row if cell) for row in modules)
    total = size * size
    percent = dark * 100 // total
    lower = abs(percent - 50) // 5
    score += lower * 10
    return score


def qr_matrix(text):
    """Boolean module matrix (True is dark), no quiet zone."""
    payload = text.encode("utf-8")
    if len(payload) > MAX_QR_BYTES:
        raise ValueError("payload too long for QR versions 1-10 at level M")
    version = _pick_version(len(payload))
    codewords = _data_codewords(payload, version)
    base = _place_data(_base_matrix(version), codewords, version)
    # Function modules are the ones the base matrix set before data
    # placement; recompute that set to know where masks may flip.
    function = _base_matrix(version)
    best = None
    best_score = None
    for mask in range(8):
        candidate = [row[:] for row in base]
        for r in range(len(candidate)):
            for c in range(len(candidate)):
                if function[r][c] is None and _MASKS[mask](r, c):
                    candidate[r][c] = not candidate[r][c]
        _apply_format(candidate, mask)
        score = _penalty(candidate)
        if best_score is None or score < best_score:
            best = candidate
            best_score = score
    return best


def qr_svg(text, label):
    """Inline SVG for the QR code; colors come from CSS tokens."""
    matrix = qr_matrix(text)
    size = len(matrix)
    quiet = 4
    total = size + quiet * 2
    parts = []
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                parts.append(f"M{c + quiet} {r + quiet}h1v1h-1z")
    path = "".join(parts)
    return (
        f'<svg class="qr-code" viewBox="0 0 {total} {total}" '
        f'role="img" aria-label="{label}">'
        f'<rect class="qr-bg" width="{total}" height="{total}"></rect>'
        f'<path class="qr-modules" d="{path}"></path></svg>'
    )
