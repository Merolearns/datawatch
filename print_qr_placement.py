"""Function pattern and data placement for QR matrices (track RS).

The function pattern placement (finder, timing, and alignment
patterns, format and version information areas) and the data
placement walk moved verbatim from print_qr_matrix, which
re-exports every name here; print_identity re-exports them
onward. This leaf imports nothing and never imports
print_qr_matrix.

Patch seams: print_qr_matrix.qr_matrix resolves _base_matrix and
_place_data through the print_qr_matrix module globals, so
patching those names on print_qr_matrix still governs matrix
assembly, while patching them here does not reach qr_matrix.
Inside this leaf, _base_matrix reads _ALIGNMENT and
_VERSION_INFO from these globals and _place_data reads
_REMAINDER_BITS from these globals, so patching the constants on
print_qr_matrix no longer affects placement internals; patch
print_qr_placement for the placement bodies and constants.
"""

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
