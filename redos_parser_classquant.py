"""Character-class and quantifier parsing for the static pattern
parser (track TW).

Extracted verbatim from redos_parser: the character-class and
quantifier methods of _Parser. They live on a mixin that _Parser
inherits, alongside the escape mixin in redos_escapes (track OG),
so the parser keeps its exact method set and callers are
unchanged. redos_parser re-exports the mixin; patch
redos_parser_classquant for class or quantifier behavior. The
class method resolves class escapes through the composed parser
(self._parse_class_escape, from redos_escapes) at call time, and
the error type comes from redos_errors, the same object
redos_parser re-exports.
"""

import re

from redos_errors import PatternUnsafeError


class _ClassQuantMixin:
    """Character-class and quantifier methods for _Parser (see
    redos_parser).

    The methods walk the parser state (s, i, n) that _Parser.__init__
    sets up; the mixin is never instantiated on its own.
    """

    def _parse_class(self):
        # self.s[self.i] == "["
        self.i += 1
        negated = False
        if self.s[self.i : self.i + 1] == "^":
            negated = True
            self.i += 1
        chars = set()
        first = True
        while self.i < self.n:
            ch = self.s[self.i]
            if ch == "]" and not first:
                self.i += 1
                break
            first = False
            if ch == "\\":
                got = self._parse_class_escape()
                if got is None:
                    return ("class", None)
                chars |= got
                continue
            if (
                self.i + 2 < self.n
                and self.s[self.i + 1] == "-"
                and self.s[self.i + 2] != "]"
                and self.s[self.i + 2] != "\\"
            ):
                lo, hi = ch, self.s[self.i + 2]
                if ord(hi) - ord(lo) > 255:
                    return ("class", None)
                if ord(lo) <= ord(hi):
                    chars.update(chr(o) for o in range(ord(lo), ord(hi) + 1))
                else:
                    chars.add(ch)
                    chars.add("-")
                    chars.add(hi)
                self.i += 3
                continue
            chars.add(ch)
            self.i += 1
        else:
            raise PatternUnsafeError("unterminated character class")
        if negated or len(chars) > 256:
            return ("class", None)
        return ("class", frozenset(chars))

    def _parse_quantifier(self):
        if self.i >= self.n:
            return None
        ch = self.s[self.i]
        if ch == "*":
            quant = (0, None)
            self.i += 1
        elif ch == "+":
            quant = (1, None)
            self.i += 1
        elif ch == "?":
            quant = (0, 1)
            self.i += 1
        elif ch == "{":
            match = re.match(r"\{(\d+)(,(\d*))?\}", self.s[self.i :])
            if not match:
                return None  # "{" is a literal (re.compile agrees)
            low = int(match.group(1))
            if match.group(2) is None:
                high = low
            elif match.group(3):
                high = int(match.group(3))
            else:
                high = None
            quant = (low, high)
            self.i += len(match.group(0))
        else:
            return None
        # Lazy "?" or possessive "+" suffix.
        if self.i < self.n and self.s[self.i] in "?+":
            self.i += 1
        return quant
