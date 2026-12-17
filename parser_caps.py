"""Shared delivery parser caps, one source of truth.

Extracted from parsers.py (track HB) so the JSON parser leaf and
the resident CSV/XLSX parsers read the same caps dynamically
through this module. Patch these names here in tests; parsers and
engine re-export the values for existing callers.
"""

MAX_TEXT = 5_000_000
MAX_ROWS = 20_000
MAX_SCANNED_ROWS = 25_000
MAX_HEADER = 200
MAX_RAW_WIDTH = 1_000
MAX_CELL = 50_000
MAX_CELLS = 500_000
