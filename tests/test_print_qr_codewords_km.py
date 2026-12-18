"""Track KM pins: QR codeword encoding extracted to a leaf.

print_identity re-exports every moved name identically; the leaf
never imports print_identity. Patch print_qr_codewords for
leaf-internal calls.
"""

import subprocess
import sys

import print_identity
import print_qr_codewords

MOVED = [
    "_BLOCKS_M", "_EXP", "_LOG", "_data_codewords", "_gf_mul",
    "_i", "_pick_version", "_poly_mul", "_rs_generator",
    "_rs_remainder", "_x",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(print_identity, name) is getattr(
            print_qr_codewords, name), name


def test_leaf_isolation():
    code = (
        "import sys; import print_qr_codewords; "
        "assert 'print_identity' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_codewords_round_trip():
    payload = b"https://example.com/share/x"
    version = print_qr_codewords._pick_version(len(payload))
    codewords = print_qr_codewords._data_codewords(payload, version)
    ec_len, groups = print_qr_codewords._BLOCKS_M[version]
    total = sum(count * (size + ec_len) for count, size in groups)
    assert len(codewords) == total
    assert all(0 <= byte <= 255 for byte in codewords)
    # Deterministic, and the resident path agrees.
    assert codewords == print_identity._data_codewords(payload, version)
    assert print_qr_codewords._pick_version(213) == 10
    try:
        print_qr_codewords._pick_version(214)
    except ValueError:
        pass
    else:
        raise AssertionError("oversize payload must raise")


def test_matrix_round_trip_unchanged():
    matrix = print_identity.qr_matrix("https://example.com/share/x")
    assert len(matrix) == len(matrix[0]) == 29
    assert matrix[0][:7] == [True] * 7
    svg = print_identity.qr_svg("https://example.com/share/x", "QR")
    assert 'class="qr-code"' in svg
    assert print_identity.verification_code(42, 87.5).startswith("DW-")
