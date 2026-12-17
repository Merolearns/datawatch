"""Track EM store split pins: ops re-auth extracted, re-exported."""

import reauth
import store

REAUTH_NAMES = [
    "OPS_REAUTH_LIMIT",
    "OPS_REAUTH_IP_LIMIT",
    "OPS_REAUTH_GLOBAL_LIMIT",
    "OPS_REAUTH_WINDOW_SECONDS",
    "OPS_REAUTH_RESERVATION_LEASE_SECONDS",
    "OPS_REAUTH_INFLIGHT_ADMIN_LIMIT",
    "OPS_REAUTH_INFLIGHT_IP_LIMIT",
    "OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT",
    "OPS_REAUTH_CYCLE_FREE_LIMIT",
    "OPS_REAUTH_RESERVATION_MAX_SECONDS",
    "_ensure_sighting_tables",
    "_purge_ops_reauth_rows",
    "_ops_reauth_moment",
    "ops_reauth_locked",
    "ops_reauth_failures_in_window",
    "ops_reauth_spray_locked",
    "record_ops_reauth_failure",
    "heartbeat_ops_reauth_reservation",
    "release_ops_reauth_attempt",
    "confirm_ops_reauth_failure",
    "purge_ops_reauth_failures",
    "settle_interrupted_reservations",
    "ops_reauth_inflight",
    "ops_reauth_inflight_scope",
    "reset_ops_reauth_failures",
    "audit_ops_reauth_failure",
    "audit_ops_reauth_spray_lock",
    "audit_ops_reauth_inflight_refusal",
]


def test_reauth_names_reexported_identically():
    for name in REAUTH_NAMES:
        assert getattr(store, name) is getattr(reauth, name), name


def test_reauth_constants_reexported():
    assert store.OPS_REAUTH_LIMIT == 5
    assert store.OPS_REAUTH_WINDOW_SECONDS == 900
    assert store.OPS_REAUTH_RESERVATION_MAX_SECONDS == 150


def test_reauth_round_trip_through_store(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "em-admin", "x")
    assert not store.ops_reauth_locked(db, uid)
    row_id = store.record_ops_reauth_failure(
        db, uid, reserve=True)
    assert row_id
    count, _age = store.ops_reauth_inflight(db)
    assert count == 1
    assert store.heartbeat_ops_reauth_reservation(db, row_id)
    store.confirm_ops_reauth_failure(db, row_id)
    failures, _unlock = store.ops_reauth_failures_in_window(
        db, uid)
    assert failures == 1
    store.reset_ops_reauth_failures(db, uid)
    failures, _unlock = store.ops_reauth_failures_in_window(
        db, uid)
    assert failures == 0
