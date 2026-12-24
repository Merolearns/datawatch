"""Bounded mail dispatch queue and worker pool (track OU).

Split out of mailer.py. This leaf owns the in-process queue, the two
daemon worker threads, and the drop counting around them. Queued mail
is lost on restart, exactly as before.

The collaborators dispatch needs (send_now, transport_name,
_guard_blocked, _count) are injected by the mailer.dispatch wrapper,
which passes mailer's current globals at call time. That keeps the
established patch seams working: patching mailer.send_now intercepts
both inline delivery and queued delivery, because the wrapper hands
the workers a trampoline that resolves mailer.send_now when each item
is processed, not the function that was current when a worker thread
started. Patching mailer.dispatch replaces dispatch entirely. To stub
the queue machinery itself, patch this module, mail_dispatch.

The logger name stays "mailer" on purpose: log routing and filters
key on it, so this leaf logs under the same name as mailer.py.

Two constraints future editors must keep: the worker loop's only
external collaborator is the send function it is handed, so the
trampoline covers it fully; if the loop ever needs another
collaborator, that one needs the same call-time treatment. And this
leaf's dispatch is internal: mailer.dispatch is its only caller,
because the worker pool is a process-wide singleton and whichever
send function starts it is the one queued mail uses.
"""

import logging
import os
import queue
import threading

logger = logging.getLogger("mailer")

_queue = queue.Queue(maxsize=100)
_workers = []
_workers_lock = threading.Lock()


def _worker(send_now):
    while True:
        to, subject, text, kind = _queue.get()
        try:
            send_now(to, subject, text, kind=kind)
        finally:
            _queue.task_done()


def dispatch(to, subject, text, *, kind="mail", send_now,
             transport_name, guard_blocked, count):
    """Queue one email for best-effort delivery. Never raises.

    Returns True when queued (or delivered inline under
    DATAWATCH_MAIL_SYNC=1), False when dropped. Callers must not treat
    True as proof of delivery. The four keyword arguments are the
    collaborators mailer.dispatch injects from its own globals.
    """
    try:
        if os.environ.get("DATAWATCH_MAIL_SYNC") == "1":
            return send_now(to, subject, text, kind=kind)
        if transport_name() == "resend":
            blocked = guard_blocked(kind)
            if blocked:
                total = count(blocked)
                logger.warning(
                    "event=mail_%s kind=%s total=%s",
                    blocked, kind, total)
                return False
        with _workers_lock:
            while len(_workers) < 2:
                worker = threading.Thread(
                    target=_worker, args=(send_now,), daemon=True)
                worker.start()
                _workers.append(worker)
        _queue.put_nowait((to, subject, text, kind))
        return True
    except queue.Full:
        total = count("dropped")
        logger.warning("event=mail_queue_full kind=%s dropped_total=%s", kind, total)
        return False
    except Exception as exc:  # noqa: BLE001 - deliberate: mail must never break a user action
        total = count("failed")
        logger.warning(
            "event=mail_dispatch_error kind=%s error_type=%s failures_total=%s",
            kind,
            type(exc).__name__,
            total,
        )
        return False
