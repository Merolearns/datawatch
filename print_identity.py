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

The codeword encoding lives in print_qr_codewords and the matrix
assembly and SVG rendering live in print_qr_matrix; this module
re-exports every name from both, so callers keep one import.
Patch print_qr_matrix for matrix-internal calls and
print_qr_codewords for codeword-internal calls.
"""

import base64
import hashlib

from print_qr_codewords import (  # noqa: F401
    _BLOCKS_M,
    _EXP,
    _LOG,
    _data_codewords,
    _gf_mul,
    _i,
    _pick_version,
    _poly_mul,
    _rs_generator,
    _rs_remainder,
    _x,
)
from print_qr_matrix import (  # noqa: F401
    MAX_QR_BYTES,
    _ALIGNMENT,
    _MASKS,
    _REMAINDER_BITS,
    _VERSION_INFO,
    _apply_format,
    _base_matrix,
    _format_bits,
    _penalty,
    _place_data,
    qr_matrix,
    qr_svg,
)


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
