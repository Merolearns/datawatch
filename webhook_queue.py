"""Fair webhook queue: bounded, round-robin across datasets.

Extracted verbatim from webhook_guards.py (track GN).
webhook_guards re-exports every name here, so existing callers
are unchanged. Patch targets for tests are this module, where
the code now lives.
"""

import collections
import queue
import threading


# Webhook queue fairness (track CI): one noisy dataset must not
# fill the shared queue or hold both workers while another
# dataset's alert waits. Deliveries drain round-robin across
# datasets, one dataset queues at most half the queue, and one
# dataset delivers at most one at a time. This is drain
# fairness: two datasets at their queued caps still fill the
# queue for a third, and a lone dataset uses one worker by
# design. Track EC: the payload persists in the durable
# job queue (jobqueue.py), so queued work survives a
# restart and the scheduler drains it; the in-memory
# queue is only the fairness/wakeup shim. Excess drops
# are logged, and deliveries already
# queued when the breaker opens still attempt (admission, not
# dequeue, is where the breaker stops work).
WEBHOOK_QUEUE_MAX = 100
WEBHOOK_DATASET_QUEUE_CAP = 50
WEBHOOK_DATASET_INFLIGHT_CAP = 1


class _FairWebhookQueue:
    """Bounded queue draining round-robin across datasets.

    Items are (db_path, dataset_id, alert_id, url, payload).
    put_nowait raises queue.Full at the total bound or the
    per-dataset queued bound. get blocks until a dataset under
    its in-flight bound has work; task_done(item) releases the
    in-flight slot.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._buckets = {}
        self._order = collections.deque()
        self._queued = 0
        self._inflight = {}
        self._unfinished = 0

    @staticmethod
    def _key(item):
        return (str(item[0]), item[1])

    def put_nowait(self, item):
        key = self._key(item)
        with self._cond:
            bucket = self._buckets.get(key)
            if self._queued >= WEBHOOK_QUEUE_MAX or (
                    bucket is not None
                    and len(bucket) >= WEBHOOK_DATASET_QUEUE_CAP):
                raise queue.Full
            if bucket is None:
                bucket = self._buckets[key] = collections.deque()
            if not bucket:
                self._order.append(key)
            bucket.append(item)
            self._queued += 1
            self._unfinished += 1
            self._cond.notify_all()

    def get(self):
        with self._cond:
            while True:
                for _ in range(len(self._order)):
                    key = self._order.popleft()
                    bucket = self._buckets.get(key)
                    if not bucket:
                        continue
                    if self._inflight.get(key, 0) >= \
                            WEBHOOK_DATASET_INFLIGHT_CAP:
                        self._order.append(key)
                        continue
                    item = bucket.popleft()
                    self._queued -= 1
                    self._inflight[key] = \
                        self._inflight.get(key, 0) + 1
                    if bucket:
                        self._order.append(key)
                    return item
                self._cond.wait()

    def task_done(self, item=None):
        with self._cond:
            if item is not None:
                key = self._key(item)
                remaining = self._inflight.get(key, 0) - 1
                if remaining > 0:
                    self._inflight[key] = remaining
                else:
                    self._inflight.pop(key, None)
            # Guard against a double task_done driving counts
            # negative and silently lifting the bounds.
            self._unfinished = max(0, self._unfinished - 1)
            self._cond.notify_all()

    def qsize(self):
        with self._cond:
            return self._queued

    def join(self):
        with self._cond:
            while self._unfinished:
                self._cond.wait()


_webhook_queue = _FairWebhookQueue()
