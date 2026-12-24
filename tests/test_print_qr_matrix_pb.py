"""Track PB pins: QR matrix assembly lives in print_qr_matrix.

print_identity re-exports every moved name by identity, so its
callers (run pages, share pages) are unchanged. The leaf is the
canonical patch target for matrix-internal calls.
"""

import pickle
import subprocess
import sys

import pytest

import print_identity
import print_qr_matrix

MOVED = [
    "_ALIGNMENT",
    "_REMAINDER_BITS",
    "_VERSION_INFO",
    "MAX_QR_BYTES",
    "_MASKS",
    "_base_matrix",
    "_place_data",
    "_format_bits",
    "_apply_format",
    "_penalty",
    "qr_matrix",
    "qr_svg",
]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(print_identity, name) is getattr(
            print_qr_matrix, name), name


def test_leaf_does_not_import_print_identity():
    code = (
        "import sys; import print_qr_matrix; "
        "assert 'print_identity' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True)
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path_round_trip():
    assert pickle.loads(pickle.dumps(print_qr_matrix.qr_matrix)) \
        is print_qr_matrix.qr_matrix
    assert pickle.loads(pickle.dumps(print_qr_matrix.qr_svg)) \
        is print_qr_matrix.qr_svg


def test_old_path_pickle_resolves_through_reexport():
    # A pickle recorded against the pre-split module path still
    # resolves, because print_identity re-exports the same object.
    blob = b"cprint_identity\nqr_matrix\n."
    assert pickle.loads(blob) is print_qr_matrix.qr_matrix


def test_qr_matrix_round_trip_deterministic():
    text = "https://example.com/share/x"
    first = print_identity.qr_matrix(text)
    assert first == print_qr_matrix.qr_matrix(text)
    assert len(first) == 29  # version 3
    assert all(len(row) == 29 for row in first)
    assert all(cell in (True, False) for row in first for cell in row)


def test_qr_matrix_rejects_oversize_payload():
    with pytest.raises(ValueError) as excinfo:
        print_identity.qr_matrix("z" * (print_identity.MAX_QR_BYTES + 1))
    assert str(excinfo.value) == \
        "payload too long for QR versions 1-10 at level M"


def test_qr_svg_round_trip_matches_leaf():
    svg = print_identity.qr_svg("https://example.com/share/x", "Share link")
    assert svg == print_qr_matrix.qr_svg(
        "https://example.com/share/x", "Share link")
    assert svg.startswith('<svg class="qr-code" viewBox="0 0 37 37"')
    assert 'aria-label="Share link"' in svg
    assert '<path class="qr-modules" d="M' in svg


def test_leaf_is_canonical_patch_target(monkeypatch):
    class Sentinel(Exception):
        pass

    def fake_pick_version(payload_len):
        raise Sentinel(payload_len)

    monkeypatch.setattr(print_qr_matrix, "_pick_version", fake_pick_version)
    with pytest.raises(Sentinel) as excinfo:
        print_qr_matrix.qr_matrix("https://example.com/share/x")
    assert excinfo.value.args[0] == \
        len("https://example.com/share/x".encode("utf-8"))


def test_verification_code_stays_resident_and_unchanged():
    assert print_identity.verification_code.__module__ == "print_identity"
    assert print_identity.verification_code(42, 87.5) == "DW-Z65N-6W5K"
