r"""First-set analysis for the ReDoS static checker in redos.py.

Extracted from redos.py (track SJ) with behavior unchanged. These
helpers compute, for each parsed atom and alternation branch, the set
of characters that can appear first in a match (the "first-set"), plus
whether the atom or branch can match the empty string. redos.py uses
them to decide whether a quantified group is ambiguous: two branches
whose first-sets overlap can match the same text, which is one of the
statically rejected catastrophic shapes.

First-sets use None to mean ANY (".", negated class, \D, ...).
Character classes are expanded to frozensets; \w / \d / \s use their
ASCII sets -- Unicode word/space characters beyond ASCII are a known
gap, covered by the runtime guard in redos.py instead of the static
check.

The leaf binds PatternUnsafeError from redos_parser, the identical
exception object redos.py re-exports, and never imports redos.py, so
importing this leaf does not load the resident module.
"""

from redos_parser import PatternUnsafeError

# First-sets use None to mean ANY (".", negated class, \D, ...). Character
# classes are expanded to frozensets; \w / \d / \s use their ASCII sets --
# Unicode word/space characters beyond ASCII are a known gap, covered by
# the runtime guard instead of the static check.


def _atom_first(atom):
    """First-set of one atom: (frozenset-or-None-for-ANY, nullable)."""
    kind = atom[0]
    if kind == "char":
        return frozenset((atom[1],)), False
    if kind == "class":
        return atom[1], False
    if kind == "dot":
        return None, False
    if kind in ("anchor", "empty"):
        return frozenset(), True
    if kind == "backref":
        return None, False
    if kind == "group":
        _, branches, lookaround = atom
        if lookaround:
            return frozenset(), True
        first = set()
        any_first = False
        nullable = False
        for branch in branches:
            branch_first, branch_nullable = _branch_first(branch)
            if branch_nullable:
                nullable = True
            if branch_first is None:
                any_first = True
            else:
                first |= branch_first
        return (None if any_first else frozenset(first), nullable)
    raise PatternUnsafeError("internal: unknown atom")


def _branch_first(branch):
    """First-set of one alternation branch: (set-or-None, nullable)."""
    first = set()
    any_first = False
    nullable = True
    for atom, quant in branch:
        atom_first, atom_nullable = _atom_first(atom)
        if atom_first is None:
            any_first = True
        else:
            first |= atom_first
        if quant is not None and quant[0] == 0:
            atom_nullable = True
        if not atom_nullable:
            nullable = False
            break
    return (None if any_first else frozenset(first), nullable)


def _group_has_quantifier(branches):
    for branch in branches:
        for atom, quant in branch:
            if quant is not None:
                return True
            if atom[0] == "group" and _group_has_quantifier(atom[1]):
                return True
    return False


def _sets_overlap(a, b):
    # None means ANY: overlaps everything.
    if a is None or b is None:
        return True
    return bool(a & b)


def _ambiguous_alternation(branches):
    if len(branches) < 2:
        return False
    firsts = []
    for branch in branches:
        first_set, nullable = _branch_first(branch)
        if nullable:
            # An empty-matching branch overlaps every other branch.
            return True
        firsts.append(first_set)
    for i in range(len(firsts)):
        for j in range(i + 1, len(firsts)):
            if _sets_overlap(firsts[i], firsts[j]):
                return True
    return False
