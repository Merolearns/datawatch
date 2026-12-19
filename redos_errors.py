"""Pattern error types and ASCII character sets for the ReDoS guards.

Extracted verbatim from redos_parser (track MK): the two pattern
error types and the ASCII character sets the static parser expands
character classes against. redos_parser re-exports every name here
so existing callers are unchanged, and redos re-exports them in
turn. Patch redos_errors for the error types or the sets.
"""

_DIGITS = frozenset("0123456789")
_WORD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_SPACES = frozenset(" \t\n\r\f\v")


class PatternUnsafeError(Exception):
    """A pattern is statically unsafe (or unparseable) for contract use."""

    def __init__(self, message, column=None, pattern=None):
        super().__init__(message)
        self.column = column
        self.pattern = pattern


class PatternTimeoutError(PatternUnsafeError):
    """A pattern match exceeded its wall-clock budget."""
