"""QR codeword encoding for print identity (track KM).

Byte mode, error correction level M, versions 1 to 10: the block
table, GF(256) arithmetic, Reed-Solomon remainder, data codeword
assembly with interleaving, and version picking. Extracted
verbatim from print_identity, which re-exports every name here.
Patch print_qr_codewords for leaf-internal calls; patch
print_identity for its resident qr_matrix lookups.
"""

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
