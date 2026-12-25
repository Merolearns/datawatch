"""QR matrix assembly and SVG rendering for print identity (track PB).

Byte mode, error correction level M, versions 1 to 10: function
pattern placement, data placement, mask selection by penalty
score, and the inline SVG rendering. The mask patterns and the
format information live in print_qr_format and are re-exported
here; qr_matrix resolves them through this module's globals, but
_apply_format resolves _format_bits through the leaf, so patch
print_qr_format._format_bits for the format computation. The
function pattern and data placement live in print_qr_placement
and are re-exported here; qr_matrix resolves _base_matrix and
_place_data through this module's globals, but the placement
bodies read their constants through the leaf, so patch
print_qr_placement for the placement internals.
Extracted verbatim from print_identity, which re-exports
every name here. Patch print_qr_matrix for leaf-internal calls;
patch print_identity only for its resident verification_code
lookups.
"""

from print_qr_codewords import _data_codewords, _pick_version
from print_qr_format import (  # noqa: F401
    _MASKS,
    _apply_format,
    _format_bits,
)
from print_qr_placement import (  # noqa: F401
    _ALIGNMENT,
    _REMAINDER_BITS,
    _VERSION_INFO,
    _base_matrix,
    _place_data,
)

MAX_QR_BYTES = 213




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
