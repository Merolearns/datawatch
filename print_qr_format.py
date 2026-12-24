"""QR mask patterns and format information (track RD).

The eight mask patterns, the format-information bit computation,
and the format placement moved verbatim from print_qr_matrix,
which re-exports every name here and whose qr_matrix keeps
calling them through its own module globals, so patching
print_qr_matrix._apply_format or print_qr_matrix._MASKS still
governs matrix assembly. The reverse seam changed: _apply_format
resolves _format_bits through this leaf's globals, so patching
print_qr_matrix._format_bits no longer intercepts it (patch
print_qr_format._format_bits instead), and rebinding
print_qr_format._MASKS does not reach qr_matrix, which reads the
print_qr_matrix binding; mutating the shared list object itself
is seen by both. Patch print_qr_format for the mask and format
bodies themselves. The two functions report this module as their
__module__, which also changes traceback and inspect labels;
the _MASKS lambdas were never picklable, before or after the
move, so pickle coverage applies to the named functions only.
This leaf imports nothing.
"""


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
