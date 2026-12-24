"""Escape handling for the static pattern parser (track OG).

Extracted verbatim from redos_parser: the escape-resolution methods
of _Parser, covering escapes inside and outside character classes,
single escaped characters, and hex escapes. They live on a mixin
that _Parser inherits, so the parser keeps its exact method set and
callers are unchanged. redos_parser re-exports the mixin; patch
redos_escapes for escape behavior. The error types and ASCII sets
come from redos_errors, the same objects redos_parser re-exports.
"""

from redos_errors import (
    PatternUnsafeError,
    _DIGITS,
    _SPACES,
    _WORD,
)


class _EscapeMixin:
    """Escape-resolution methods for _Parser (see redos_parser).

    The methods walk the parser state (s, i, n) that _Parser.__init__
    sets up; the mixin is never instantiated on its own.
    """

    def _parse_class_escape(self):
        # Inside [...]; returns a set of chars, or None for ANY.
        self.i += 1  # consume backslash
        if self.i >= self.n:
            raise PatternUnsafeError("trailing backslash")
        c = self.s[self.i]
        self.i += 1
        if c == "d":
            return set(_DIGITS)
        if c == "D":
            return None
        if c == "w":
            return set(_WORD)
        if c == "W":
            return None
        if c == "s":
            return set(_SPACES)
        if c == "S":
            return None
        if c in "bB":
            # Inside a class, \b is the backspace character.
            return {"\b"} if c == "b" else set()
        return {self._escape_char(c)}

    def _escape_char(self, c):
        # Resolve a single escaped character to its literal value.
        simple = {
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "f": "\f",
            "v": "\v",
            "a": "\a",
        }
        if c in simple:
            return simple[c]
        if c == "x":
            return chr(self._take_hex(2, "x"))
        if c == "u":
            return chr(self._take_hex(4, "u"))
        if c == "U":
            return chr(self._take_hex(8, "U"))
        if c == "0":
            # \0 plus up to two octal digits.
            digits = ""
            while len(digits) < 2 and self.i < self.n and self.s[self.i] in "01234567":
                digits += self.s[self.i]
                self.i += 1
            return chr(int("0" + digits, 8)) if digits else "\0"
        return c

    def _take_hex(self, count, what):
        text = self.s[self.i : self.i + count]
        if len(text) != count:
            raise PatternUnsafeError(f"bad \\{what} escape")
        try:
            value = int(text, 16)
        except ValueError:
            raise PatternUnsafeError(f"bad \\{what} escape") from None
        self.i += count
        return value

    def _parse_escape(self):
        # Outside [...]; returns an atom.
        self.i += 1  # consume backslash
        if self.i >= self.n:
            raise PatternUnsafeError("trailing backslash")
        c = self.s[self.i]
        self.i += 1
        if c == "d":
            return ("class", _DIGITS)
        if c == "D":
            return ("class", None)
        if c == "w":
            return ("class", _WORD)
        if c == "W":
            return ("class", None)
        if c == "s":
            return ("class", _SPACES)
        if c == "S":
            return ("class", None)
        if c in "bB":
            return ("anchor",)
        if c in "AZz":
            return ("anchor",)
        if c in "123456789":
            return ("backref", int(c))
        if c == "N":
            if self.s[self.i : self.i + 1] == "{":
                end = self.s.find("}", self.i)
                if end == -1:
                    raise PatternUnsafeError("bad \\N escape")
                self.i = end + 1
                return ("class", None)
            return ("char", "N")
        return ("char", self._escape_char(c))
