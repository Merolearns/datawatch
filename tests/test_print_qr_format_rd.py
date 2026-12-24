"""Track RD pins: QR mask patterns and format info live in
print_qr_format.

The leaf holds the eight mask patterns, the format-information
bit computation, and the format placement. print_qr_matrix
re-exports all three names and print_identity re-exports them
onward, so the identity chain is the same object at every hop.
qr_matrix stays resident in print_qr_matrix and keeps resolving
the mask list and the format placement through its own module
globals, so patching them on print_qr_matrix still governs
matrix assembly.
"""

import pickle
import subprocess
import sys

import print_identity
import print_qr_format
import print_qr_matrix


def test_reexport_identity_chain():
    assert print_qr_matrix._MASKS is print_qr_format._MASKS
    assert print_qr_matrix._format_bits is print_qr_format._format_bits
    assert print_qr_matrix._apply_format is print_qr_format._apply_format
    assert print_identity._MASKS is print_qr_format._MASKS
    assert print_identity._format_bits is print_qr_format._format_bits
    assert print_identity._apply_format is print_qr_format._apply_format


def test_module_home_is_leaf():
    assert print_qr_format._format_bits.__module__ == "print_qr_format"
    assert print_qr_format._apply_format.__module__ == "print_qr_format"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import print_qr_format; "
        "assert 'print_qr_matrix' not in sys.modules; "
        "assert 'print_identity' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run([sys.executable, "-c", code],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(print_qr_format._format_bits)
    assert pickle.loads(blob) is print_qr_format._format_bits
    blob = pickle.dumps(print_qr_format._apply_format)
    assert pickle.loads(blob) is print_qr_format._apply_format


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cprint_qr_matrix\n_format_bits\n."
    assert pickle.loads(blob) is print_qr_format._format_bits
    blob = b"cprint_qr_matrix\n_apply_format\n."
    assert pickle.loads(blob) is print_qr_format._apply_format


def test_masks_truth_table_samples():
    # (row, col) samples checked against the eight mask formulas.
    assert [m(3, 5) for m in print_qr_format._MASKS] == [
        True, False, False, False, True, False, False, True]
    assert [m(0, 0) for m in print_qr_format._MASKS] == [True] * 8
    assert len(print_qr_format._MASKS) == 8


def test_format_bits_exact_values():
    # The 15-bit format strings for level M, masks 0 to 7.
    assert [print_qr_format._format_bits(i) for i in range(8)] == [
        21522, 20773, 24188, 23371, 17913, 16590, 20375, 19104]


def test_apply_format_round_trip():
    size = 21
    modules = [[False] * size for _ in range(size)]
    result = print_qr_format._apply_format(modules, 0)
    assert result is modules
    # Dark module is always set.
    assert modules[size - 8][8] is True
    # Mask 0 format bits are 101010000010010 (21522), placed LSB
    # first up the column beside the top-left finder.
    bits = 21522
    for i in range(6):
        assert modules[i][8] == bool((bits >> i) & 1)


def test_qr_matrix_patch_seam_through_resident(monkeypatch):
    seen = []
    real = print_qr_matrix._apply_format

    def spy(modules, mask):
        seen.append(mask)
        return real(modules, mask)

    monkeypatch.setattr(print_qr_matrix, "_apply_format", spy)
    print_qr_matrix.qr_matrix("seam check")
    assert seen == list(range(8))


def test_format_bits_reverse_seam(monkeypatch):
    # _apply_format resolves _format_bits through the leaf, so
    # patching the print_qr_matrix binding does not intercept it
    # and patching the leaf binding does.
    size = 21
    monkeypatch.setattr(print_qr_matrix, "_format_bits",
                        lambda mask: 0)
    modules = [[False] * size for _ in range(size)]
    print_qr_matrix._apply_format(modules, 0)
    assert modules[1][8] is True  # real mask-0 bit 1 is set
    monkeypatch.setattr(print_qr_format, "_format_bits",
                        lambda mask: 0)
    modules = [[False] * size for _ in range(size)]
    print_qr_format._apply_format(modules, 0)
    assert modules[1][8] is False
    assert modules[size - 8][8] is True  # dark module regardless


def test_masks_seams(monkeypatch):
    text = "https://example.com/share/x"
    baseline = print_qr_matrix.qr_matrix(text)
    # Rebinding the resident binding governs qr_matrix.
    monkeypatch.setattr(print_qr_matrix, "_MASKS",
                        [lambda r, c: False] * 8)
    assert print_qr_matrix.qr_matrix(text) != baseline
    monkeypatch.undo()
    # Mutating the shared list object is seen by both modules.
    original = list(print_qr_format._MASKS)
    for i in range(8):
        print_qr_format._MASKS[i] = lambda r, c: True
    try:
        assert print_qr_matrix.qr_matrix(text) != baseline
    finally:
        print_qr_format._MASKS[:] = original
    # Rebinding the leaf binding does not reach qr_matrix.
    monkeypatch.setattr(print_qr_format, "_MASKS",
                        [lambda r, c: False] * 8)
    assert print_qr_matrix.qr_matrix(text) == baseline


def test_qr_matrix_output_unchanged_through_chain():
    text = "https://example.com/share/x"
    assert print_identity.qr_matrix(text) == \
        print_qr_matrix.qr_matrix(text)
    svg = print_identity.qr_svg(text, "QR")
    assert svg == print_qr_matrix.qr_svg(text, "QR")
    assert svg.startswith('<svg class="qr-code"')
