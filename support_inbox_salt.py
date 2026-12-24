"""Carry-clear salt for the admin support inbox (track RO).

The per-session salt behind the cross-tab clear hashes,
split verbatim from support_inbox_core.py with no
behavior change. support_inbox_core keeps a thin wrapper
under the original name, because a pre-existing pin holds
the public name's module home on support_inbox_core (the
track RM residency pin, the track RC wrapper precedent);
patch this module for the salt body itself.
"""

import re
import secrets

from flask import session


def _carry_clear_salt():
    """Per-session salt for cross-tab clear hashes (CM).

    The storage signal carries only a hash of the
    cleared text; unsalted, a short paste could be
    guessed back from that hash by anyone who read it
    inside its brief lifetime. The salt lives in the
    signed session and is rendered only on the admin
    support page, so every tab of this session hashes
    alike while the signal alone reveals nothing
    guessable. A new sign-in mints a fresh salt.
    """
    salt = session.get("carry_clear_salt")
    if not isinstance(salt, str) or \
            not re.fullmatch(r"[0-9a-f]{32}", salt):
        salt = secrets.token_hex(16)
        session["carry_clear_salt"] = salt
    return salt
