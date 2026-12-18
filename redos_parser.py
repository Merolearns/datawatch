"""Static pattern parser for the ReDoS guards (track IV).

Extracted verbatim from redos.py: the pattern error types,
the ASCII character sets, and the minimal hand-rolled
regex parser the static checker walks. redos re-exports
every name here so existing callers are unchanged.
Patch redos_parser for parser behavior; rebinding a name
on redos does not affect the parser's own calls.
"""

import re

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



class _Parser:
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
