"""Static pattern parser for the ReDoS guards (track IV).

Extracted verbatim from redos.py: the minimal hand-rolled regex
parser the static checker walks. The pattern error types and the
ASCII character sets live in redos_errors (track MK) and are
re-exported here; redos re-exports every name so existing callers
are unchanged. The escape-resolution methods live in
redos_escapes (track OG) on a mixin _Parser inherits. Patch
redos_parser for parser behavior, redos_escapes for escape
behavior, and redos_errors for the error types or sets; rebinding
a name on redos does not affect the parser's own calls.
"""

import re

from redos_errors import (  # noqa: F401  (re-exported)
    PatternTimeoutError,
    PatternUnsafeError,
    _DIGITS,
    _SPACES,
    _WORD,
)

from redos_escapes import _EscapeMixin  # noqa: F401  (re-exported)


class _Parser(_EscapeMixin):
    """Minimal regex parser: just enough structure to detect nested
    quantifiers and ambiguous alternation under a quantifier. Callers run
    re.compile() first, so the input is always a valid pattern."""

    def __init__(self, pattern):
        self.s = pattern
        self.i = 0
        self.n = len(pattern)

    def parse(self):
        branches, _ = self._parse_alt(top=True)
        if self.i != self.n:
            raise PatternUnsafeError("could not parse pattern")
        return branches

    def _parse_alt(self, top=False):
        branches = [[]]
        while self.i < self.n:
            ch = self.s[self.i]
            if ch == "|":
                self.i += 1
                branches.append([])
                continue
            if ch == ")":
                if top:
                    # Unbalanced ")" -- re.compile would have rejected it.
                    branches[-1].append((("char", ch), None))
                    self.i += 1
                    continue
                return branches, ")"
            if ch == "(":
                atom = self._parse_group()
            elif ch == "[":
                atom = self._parse_class()
            elif ch == "\\":
                atom = self._parse_escape()
            elif ch == ".":
                self.i += 1
                atom = ("dot",)
            elif ch in "^$":
                self.i += 1
                atom = ("anchor",)
            else:
                self.i += 1
                atom = ("char", ch)
            quant = self._parse_quantifier()
            branches[-1].append((atom, quant))
        return branches, None

    def _parse_group(self):
        # self.s[self.i] == "("
        self.i += 1
        lookaround = False
        if self.s[self.i : self.i + 1] == "?":
            nxt = self.s[self.i + 1 : self.i + 2]
            if nxt == ":":
                self.i += 2
            elif nxt == "P":
                if self.s[self.i + 2 : self.i + 3] == "<":
                    end = self.s.find(">", self.i + 3)
                    if end == -1:
                        raise PatternUnsafeError("unterminated (?P<name>")
                    self.i = end + 1
                elif self.s[self.i + 2 : self.i + 3] == "=":
                    # (?P=name) -- a backreference.
                    self.i += 3
                    while self.i < self.n and self.s[self.i] != ")":
                        self.i += 1
                    self.i += 1  # consume ")"
                    return ("backref", 0)
                else:
                    raise PatternUnsafeError("unsupported group syntax")
            elif nxt in ("=", "!"):
                lookaround = True
                self.i += 2
            elif nxt == "<":
                if self.s[self.i + 2 : self.i + 3] in ("=", "!"):
                    lookaround = True
                    self.i += 3
                else:
                    raise PatternUnsafeError("unsupported group syntax")
            elif nxt == "#":
                end = self.s.find(")", self.i + 2)
                if end == -1:
                    raise PatternUnsafeError("unterminated comment")
                self.i = end + 1
                return ("empty",)
            elif nxt == ">":
                self.i += 2  # atomic group (?>...)
            else:
                # Inline flags: (?i) or (?i:...)
                j = self.i + 1
                while j < self.n and self.s[j] in "aiLmsux":
                    j += 1
                if j < self.n and self.s[j] == ")":
                    self.i = j + 1
                    return ("empty",)
                if j < self.n and self.s[j] == ":":
                    self.i = j + 1
                else:
                    raise PatternUnsafeError("unsupported group syntax")
        branches, term = self._parse_alt()
        if term != ")":
            raise PatternUnsafeError("unbalanced group")
        self.i += 1  # consume ")"
        return ("group", branches, lookaround)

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
