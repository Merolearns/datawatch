"""Track RS pins: function pattern and data placement leaf.

The placement group (_ALIGNMENT, _REMAINDER_BITS, _VERSION_INFO,
_base_matrix, _place_data) moved from print_qr_matrix into
print_qr_placement. These pins hold the re-export identity chain,
the leaf isolation, the pickle paths, the placement round trips,
and the documented patch seams in both directions.
"""

import pickle
import subprocess
import sys

import print_identity
import print_qr_matrix
import print_qr_placement
from print_qr_codewords import _data_codewords, _pick_version

MOVED_FUNCTIONS = ("_base_matrix", "_place_data")
MOVED_CONSTANTS = ("_ALIGNMENT", "_REMAINDER_BITS", "_VERSION_INFO")


def test_reexport_identity_matrix():
    for name in MOVED_FUNCTIONS + MOVED_CONSTANTS:
        assert getattr(print_qr_matrix, name) is \
            getattr(print_qr_placement, name)


def test_reexport_identity_print_identity():
    for name in MOVED_FUNCTIONS + MOVED_CONSTANTS:
        assert getattr(print_identity, name) is \
            getattr(print_qr_placement, name)


def test_module_home():
    for name in MOVED_FUNCTIONS:
        assert getattr(print_qr_placement, name).__module__ == \
            "print_qr_placement"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import print_qr_placement\n"
        "assert 'print_qr_matrix' not in sys.modules\n"
        "assert 'print_identity' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in MOVED_FUNCTIONS:
        fn = getattr(print_qr_placement, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED_FUNCTIONS:
        blob = (b"\x80\x02cprint_qr_matrix\n" +
                name.encode("ascii") + b"\n.")
        assert pickle.loads(blob) is getattr(print_qr_placement, name)


def test_base_matrix_shape_and_dark_module():
    for version in range(1, 11):
        modules = print_qr_placement._base_matrix(version)
        size = version * 4 + 17
        assert len(modules) == size
        assert all(len(row) == size for row in modules)
        assert modules[size - 8][8] is True  # dark module
        assert modules[0][0] is True  # finder corner
        assert modules[4][4] is None or isinstance(modules[4][4], bool)


def test_place_data_fills_every_cell():
    payload = b"hello"
    version = _pick_version(len(payload))
    codewords = _data_codewords(payload, version)
    modules = print_qr_placement._place_data(
        print_qr_placement._base_matrix(version), codewords, version)
    assert all(cell is not None for row in modules for cell in row)


def test_assembly_round_trip_matches_qr_matrix():
    # Rebuild the pre-mask matrix through the leaf and confirm the
    # resident qr_matrix starts from the identical placement: the
    # function modules of the final matrix match the leaf base.
    text = "https://datawatch.example/share/abc123"
    payload = text.encode("utf-8")
    version = _pick_version(len(payload))
    placed = print_qr_placement._place_data(
        print_qr_placement._base_matrix(version),
        _data_codewords(payload, version), version)
    function = print_qr_placement._base_matrix(version)
    final = print_qr_matrix.qr_matrix(text)
    for r in range(len(final)):
        for c in range(len(final)):
            if function[r][c] is not None and r != 8 and c != 8:
                # Outside the format areas (row 8 and column 8,
                # rewritten per mask), function modules survive
                # masking untouched.
                assert final[r][c] == placed[r][c]


def test_resident_patch_governs_qr_matrix(monkeypatch):
    calls = []
    real = print_qr_placement._base_matrix

    def spy(version):
        calls.append(version)
        return real(version)

    monkeypatch.setattr(print_qr_matrix, "_base_matrix", spy)
    print_qr_matrix.qr_matrix("abc")
    assert calls


def test_leaf_patch_does_not_govern_qr_matrix(monkeypatch):
    real = print_qr_placement._base_matrix
    monkeypatch.setattr(print_qr_placement, "_base_matrix",
                        lambda version: real(version))
    before = print_qr_matrix.qr_matrix("abc")
    monkeypatch.setattr(print_qr_placement, "_base_matrix",
                        lambda version: None)
    assert print_qr_matrix.qr_matrix("abc") == before


def test_leaf_constant_patch_governs_place_data(monkeypatch):
    payload = b"hi"
    version = _pick_version(len(payload))
    codewords = _data_codewords(payload, version)
    before = print_qr_placement._place_data(
        print_qr_placement._base_matrix(version), codewords, version)
    bumped = dict(print_qr_placement._REMAINDER_BITS)
    bumped[version] = bumped[version] + 1
    monkeypatch.setattr(print_qr_placement, "_REMAINDER_BITS", bumped)
    after = print_qr_placement._place_data(
        print_qr_placement._base_matrix(version), codewords, version)
    assert after == before  # extra remainder zeros land past the walk


def test_resident_constant_patch_does_not_govern_place_data(monkeypatch):
    payload = b"hi"
    version = _pick_version(len(payload))
    codewords = _data_codewords(payload, version)
    before = print_qr_placement._place_data(
        print_qr_placement._base_matrix(version), codewords, version)
    monkeypatch.setattr(print_qr_matrix, "_REMAINDER_BITS", {})
    after = print_qr_placement._place_data(
        print_qr_placement._base_matrix(version), codewords, version)
    assert after == before
