"""Mail send counters (track QU).

Extracted verbatim from mail_caps.py: the in-process send
counters (sent, failed, dropped, capped, circuit_open),
their shared dict, and the lock that guards them.
mail_caps re-exports every name here, and mailer
re-exports them from mail_caps, so callers are unchanged
and the dict and lock are the same objects at every hop.
Patch mail_send_counters (not mail_caps or mailer) for
moved behavior: the counter reads and increments resolve
in this module.
"""

import threading

_counters = {"sent": 0, "failed": 0, "dropped": 0, "capped": 0,
             "circuit_open": 0}


_counters_lock = threading.Lock()


def counters():
    with _counters_lock:
        return dict(_counters)


def _count(name):
    with _counters_lock:
        _counters[name] += 1
        return _counters[name]
