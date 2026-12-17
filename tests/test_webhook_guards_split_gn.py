"""Track GN pins: fair webhook queue slice lives in webhook_queue."""

import queue
import subprocess
import sys

import monitor
import webhook_delivery
import webhook_guards
import webhook_queue

MOVED = [
    "WEBHOOK_QUEUE_MAX",
    "WEBHOOK_DATASET_QUEUE_CAP",
    "WEBHOOK_DATASET_INFLIGHT_CAP",
    "_FairWebhookQueue",
    "_webhook_queue",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(webhook_guards, name) is getattr(
            webhook_queue, name), name
        assert getattr(monitor, name) is getattr(webhook_queue, name), name
    assert webhook_delivery._webhook_queue is webhook_queue._webhook_queue
    assert webhook_queue.WEBHOOK_QUEUE_MAX == 100
    assert webhook_queue.WEBHOOK_DATASET_QUEUE_CAP == 50
    assert webhook_queue.WEBHOOK_DATASET_INFLIGHT_CAP == 1


def test_leaf_imports_without_webhook_guards():
    code = (
        "import sys, webhook_queue; "
        "assert 'webhook_guards' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print(webhook_queue.WEBHOOK_QUEUE_MAX)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert int(out.stdout.strip()) == 100


def test_fair_queue_round_robin_round_trip():
    fair = webhook_queue._FairWebhookQueue()
    fair.put_nowait(("db", 1, "a1"))
    fair.put_nowait(("db", 1, "a2"))
    fair.put_nowait(("db", 2, "b1"))
    assert fair.qsize() == 3
    first = fair.get()
    assert first[2] == "a1"
    # Dataset 1 is at its in-flight cap, so dataset 2 drains next
    # even though a2 queued before b1.
    second = fair.get()
    assert second[2] == "b1"
    fair.task_done(first)
    third = fair.get()
    assert third[2] == "a2"
    fair.task_done(second)
    fair.task_done(third)
    fair.join()
    assert fair.qsize() == 0


def test_fair_queue_bounds_refuse_excess():
    fair = webhook_queue._FairWebhookQueue()
    for i in range(webhook_queue.WEBHOOK_DATASET_QUEUE_CAP):
        fair.put_nowait(("db", 1, i))
    try:
        fair.put_nowait(("db", 1, "overflow"))
    except queue.Full:
        pass
    else:
        raise AssertionError("per-dataset queued cap must refuse excess")
    # A different dataset still queues under the total bound.
    fair.put_nowait(("db", 2, "ok"))
    assert fair.qsize() == webhook_queue.WEBHOOK_DATASET_QUEUE_CAP + 1
