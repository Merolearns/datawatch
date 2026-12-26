"""Track TE pins: job queue claiming lives in jobqueue_claim.

The fair pick (claim) and the by-id pick (claim_id) moved
out of jobqueue verbatim. jobqueue re-exports both names
and LEASE_SECONDS by import binding; patch jobqueue_claim
for the claim bodies.
"""

import datetime
import pickle
import subprocess
import sys

import jobqueue
import jobqueue_claim
import jobqueue_outcome

UTC = datetime.timezone.utc


def _db(tmp_path):
    return str(tmp_path / "queue.db")


def _due():
    return datetime.datetime.now(UTC) + datetime.timedelta(seconds=5)


def test_reexport_identity():
    assert jobqueue.claim is jobqueue_claim.claim
    assert jobqueue.claim_id is jobqueue_claim.claim_id


def test_lease_seconds_identity_and_value():
    assert jobqueue.LEASE_SECONDS == 1800
    assert jobqueue_claim.LEASE_SECONDS == 1800
    assert jobqueue.LEASE_SECONDS is jobqueue_claim.LEASE_SECONDS


def test_module_home():
    assert jobqueue_claim.claim.__module__ == "jobqueue_claim"
    assert jobqueue_claim.claim_id.__module__ == "jobqueue_claim"


def test_enqueue_stays_resident():
    assert jobqueue.enqueue.__module__ == "jobqueue"


def test_leaf_binds_outcome_collaborators():
    assert jobqueue_claim._connect is jobqueue_outcome._connect
    assert jobqueue_claim._now is jobqueue_outcome._now
    assert jobqueue_claim._iso is jobqueue_outcome._iso
    assert jobqueue_claim.ensure_table is jobqueue_outcome.ensure_table


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import jobqueue_claim\n"
        "assert 'jobqueue' not in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(jobqueue_claim.claim, protocol=2)
    assert pickle.loads(blob) is jobqueue_claim.claim
    blob = pickle.dumps(jobqueue_claim.claim_id, protocol=2)
    assert pickle.loads(blob) is jobqueue_claim.claim_id


def test_old_path_pickle_resolves_through_reexport():
    fn = jobqueue_claim.claim
    original = fn.__module__
    try:
        fn.__module__ = "jobqueue"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is jobqueue.claim


def test_claim_round_trip_fairness(tmp_path):
    db = _db(tmp_path)
    first = jobqueue.enqueue(db, "webhook", 1, {"n": 1})
    second = jobqueue.enqueue(db, "webhook", 2, {"n": 2})
    now = _due()
    job = jobqueue.claim(db, now=now)
    assert job["id"] == first
    assert job["status"] == "running"
    assert job["attempts"] == 1
    assert job["payload"] == {"n": 1}
    # Dataset 1 has a webhook running, so the next webhook
    # claim goes to dataset 2.
    job = jobqueue.claim(db, now=now)
    assert job["id"] == second
    assert jobqueue.claim(db, now=now) is None


def test_claim_id_round_trip(tmp_path):
    db = _db(tmp_path)
    job_id = jobqueue.enqueue(db, "fetch", 7, {"n": 3})
    now = _due()
    job = jobqueue.claim_id(db, job_id, now=now)
    assert job["id"] == job_id
    assert job["payload"] == {"n": 3}
    assert job["attempts"] == 1
    assert jobqueue.claim_id(db, job_id, now=now) is None
    assert jobqueue.claim_id(db, 9999, now=now) is None


def test_stale_lease_reclaim(tmp_path):
    db = _db(tmp_path)
    job_id = jobqueue.enqueue(db, "webhook", 1, {"n": 1})
    now = _due()
    job = jobqueue.claim(db, now=now)
    assert job["id"] == job_id
    fresh = now + datetime.timedelta(seconds=jobqueue.LEASE_SECONDS - 1)
    assert jobqueue.claim(db, now=fresh) is None
    stale = now + datetime.timedelta(seconds=jobqueue.LEASE_SECONDS + 1)
    reclaimed = jobqueue.claim(db, now=stale)
    assert reclaimed["id"] == job_id
    assert reclaimed["attempts"] == 2


def test_claim_kind_filter(tmp_path):
    db = _db(tmp_path)
    jobqueue.enqueue(db, "fetch", 9, {"n": 5})
    hook = jobqueue.enqueue(db, "webhook", 9, {"n": 6})
    job = jobqueue.claim(db, kinds=["webhook"], now=_due())
    assert job["id"] == hook
    assert job["kind"] == "webhook"


def test_facade_patch_does_not_rebind_leaf(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(jobqueue, "claim", sentinel)
    assert jobqueue.claim is sentinel
    assert jobqueue_claim.claim is not sentinel
    assert jobqueue_claim.claim.__module__ == "jobqueue_claim"
