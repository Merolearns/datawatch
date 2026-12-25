"""ReDoS guards for user-supplied regex patterns in dataset contracts.

Three layers (see SECURITY-GATE-REEL20-REPORT-2026-11-14.md, finding F1):

1. Creation-time rejection -- validate_pattern() statically refuses
   patterns with known-catastrophic structure (nested quantifiers,
   ambiguous alternation under a quantifier, backreferences) before they
   are stored.
2. Runtime wall-clock guard -- safe_fullmatch() runs each per-cell match
   with the third-party `regex` module's in-thread `timeout=` (new
   dependency, pinned in requirements.txt). A thread-based guard was
   tried first and MEASURED to fail: a worker thread spinning in
   CPython's `re` holds the GIL, so the main thread could not even raise
   the timeout -- a `(a+)+$` test ran 57 s before the match finished on
   its own and the timeout never fired. The `regex` engine also handles
   most nested quantifiers natively (measured: `(a+)+$`, `([a-z]+)*$`,
   `(x+x+)+y` all return in <1 ms); the timeout covers the residue --
   measured: `(a|aa)+$` on 30 a's + "b" trips a 0.5 s timeout promptly,
   in-thread. engine.validate() also re-runs the static check once per
   column, so a legacy catastrophic pattern is refused without ever
   executing it.
3. Scheduler quarantine -- a dataset whose pattern trips the guard is
   flagged pattern_blocked (store.py) and the scheduler never re-runs it
   (monitor.py); a successful manual run clears the flag.

Stdlib only, except for the `regex` module used for the runtime guard
(no new dependencies otherwise). The static checker is a small
hand-rolled parser -- re's own parser (sre_parse) is private and was
removed in 3.13, so it cannot be relied on.

Limits of the design, stated plainly: the static checker is a
conservative approximation -- it rejects a few shapes that are only
quadratic, not exponential (e.g. "(a+)?"), because contract patterns are
simple field validators and never need them. The `regex` engine's
timeout is checked inside its own matching loop, so it fires promptly
in-thread; the residual risk is a pattern the static checker allows
AND the `regex` engine is slow on AND that survives the 2 s budget --
no such pattern is known, and the scheduler quarantine (layer 3) bounds
any repeat exposure to one run.
"""

import re

import regex

from redos_parser import (  # noqa: F401  (re-exported)
    PatternTimeoutError,
    PatternUnsafeError,
    _DIGITS,
    _SPACES,
    _WORD,
    _Parser,
)

# First-set analysis helpers live in redos_firstsets (track SJ) and are
# re-exported here under their original names; _check_branches below
# resolves them through this module's globals, so patching a name on
# redos governs the checker, while patching the leaf does not.
from redos_firstsets import (  # noqa: F401  (re-exported)
    _ambiguous_alternation,
    _atom_first,
    _branch_first,
    _group_has_quantifier,
    _sets_overlap,
)

MAX_PATTERN_LENGTH = 500
PATTERN_TIMEOUT_SECONDS = 2.0


# --- Static checker -------------------------------------------------------

def _check_branches(branches):
    for branch in branches:
        for atom, quant in branch:
            if atom[0] == "backref":
                raise PatternUnsafeError(
                    "backreferences (\\1, \\2, ...) are not allowed in "
                    "contract patterns: they can make matching exponential"
                )
            if atom[0] == "group":
                _check_branches(atom[1])
                if quant is not None:
                    if _group_has_quantifier(atom[1]):
                        raise PatternUnsafeError(
                            "nested quantifier: a repeated group must not "
                            "contain another repetition -- it can make "
                            "matching exponential"
                        )
                    if _ambiguous_alternation(atom[1]):
                        raise PatternUnsafeError(
                            "ambiguous alternation under a quantifier: two "
                            "branches can match the same text -- it can "
                            "make matching exponential"
                        )


def compile_pattern(pattern):
    """Compile a user pattern for execution; returns a regex-compiled
    pattern. Raises re.error for invalid syntax (callers treat that as
    "skip this pattern", as before) and PatternUnsafeError for statically
    unsafe patterns (callers quarantine the dataset). The pattern must
    compile under both `re` (the validity check) and `regex` (the engine
    that will run it)."""
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise PatternUnsafeError(
            f"pattern is {len(pattern)} characters (max {MAX_PATTERN_LENGTH})"
        )
    re.compile(pattern)
    try:
        compiled = regex.compile(pattern)
    except regex.error as exc:
        raise re.error(str(exc)) from None
    _check_branches(_Parser(pattern).parse())
    return compiled


def validate_pattern(pattern):
    """Raise PatternUnsafeError if the pattern must not be stored.

    Rejects: over-long patterns, invalid regexes, nested quantifiers,
    ambiguous alternation under a quantifier, and backreferences.
    """
    try:
        compile_pattern(pattern)
    except re.error as exc:
        raise PatternUnsafeError(f"not a valid regex: {exc}") from None


# --- Runtime wall-clock guard ------------------------------------------------


def safe_fullmatch(pattern, value, timeout=PATTERN_TIMEOUT_SECONDS):
    """regex fullmatch under a wall-clock guard.

    `pattern` is a regex-compiled pattern (from compile_pattern) or a
    pattern string. Returns True/False. Raises PatternTimeoutError if
    the match exceeds `timeout` seconds -- the `regex` engine checks the
    deadline inside its own matching loop, so the timeout fires promptly
    in-thread (a thread-based guard was measured to fail: CPython's `re`
    holds the GIL while matching, so the timeout could never fire).
    """
    compiled = pattern if hasattr(pattern, "fullmatch") else regex.compile(pattern)
    try:
        return compiled.fullmatch(value, timeout=timeout) is not None
    except TimeoutError:
        raise PatternTimeoutError(
            f"pattern match exceeded {timeout:g}s wall-clock budget"
        ) from None
