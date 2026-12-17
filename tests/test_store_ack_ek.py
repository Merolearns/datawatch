"""Track EK store split pins: acknowledgements extracted, re-exported."""

import acks
import store

ACK_NAMES = [
    "REFILL_SLOT_ORPHAN_DAYS",
    "_is_sample_contract",
    "_is_sample_contract_json",
    "_owned_dataset",
    "ACK_SCOPES",
    "MAX_ACTIVE_ACKNOWLEDGEMENTS",
    "MAX_ACK_NOTE",
    "ACK_GROWTH_MULTIPLIER",
    "ACK_GROWTH_HEADROOM",
    "MAX_ACK_CEILING",
    "ACK_EXPIRY_WARNING_DAYS",
    "ACK_ALERT_RECENT_DAYS",
    "ACK_NEAR_CEILING_SHARE",
    "MAX_ACK_AGGREGATE_CAP",
    "ACK_DEVIATION_MULTIPLIER",
    "ACK_DEVIATION_FLOOR",
    "MAX_ACK_DEVIATION_BOUND",
    "NUMERIC_AGGREGATE_RULES",
    "MAX_ACK_MATERIALITY_PERCENT",
    "ACK_MATCHED_HISTORY_KEEP",
    "ACK_MATCHED_TREND_SHOW",
    "ACK_SNAPSHOT_HISTORY_SHOW",
    "ACK_SNAPSHOT_HISTORY_KEEP",
    "ACK_BACKFILL_PROVISIONAL_DAYS",
    "ACK_REVIEW_DEADLINE_DAYS",
    "ACK_REVIEW_WARNING_DAYS",
    "ACK_PROVISIONAL_MAX_DAYS",
    "ACK_REVIEW_MAX_DAYS",
    "ACK_CADENCE_HEADROOM_DAYS",
    "MAX_EXPECTED_INTERVAL_DAYS",
    "ack_window_days",
    "dataset_delivery_interval_days",
    "ack_cadence_windows",
    "cadence_basis_snapshot",
    "_parse_cadence_basis",
    "ack_near_ceiling",
    "ack_ceiling_for",
    "_decimal_or_none",
    "_decimal_text",
    "ack_deviation_bound_for",
    "_parse_deviation_bounds_by_group",
    "_deviation_bounds_by_group_text",
    "ack_aggregate_cap_for",
    "ack_is_legacy",
    "ack_review_paused",
    "ack_aggregate_deviation_cap_for",
    "_ACK_RULE_TO_SEVERITY_KIND",
    "_init_warning_acknowledgements",
    "_ack_status",
    "_ack_is_active",
    "_cross_rule_attributed_columns",
    "_warning_group_is_acknowledgeable",
    "create_warning_acknowledgement",
    "_record_snapshot_history",
    "list_warning_acknowledgements",
    "revoke_warning_acknowledgement",
    "active_warning_acknowledgements",
    "warning_acknowledgement_matcher",
    "raise_acknowledgement_ceiling",
    "raise_acknowledgement_deviation_bound",
    "set_ack_aggregate_cap",
    "claim_next_delivery_acknowledgements",
    "consume_next_delivery_acknowledgements",
    "renew_acknowledgement",
    "_ACK_ALERT_MARKERS",
    "acknowledgement_alert_candidates",
    "mark_acknowledgement_alerted",
    "ack_refill_slot_times",
    "ack_refill_queue",
    "expire_orphan_refill_slots",
    "guard_notice_pending",
    "dismiss_guard_notice",
    "record_ack_matched_counts",
    "set_acknowledgement_materiality",
    "backfill_legacy_acknowledgements",
    "_provisional_ack",
    "confirm_backfill_acknowledgement",
    "adjust_backfill_acknowledgement",
    "rollback_backfill_acknowledgement",
    "provisional_backfills_expiring",
    "confirm_expired_provisional_backfills",
    "set_ack_review_deadline",
    "mark_ack_review_alerted",
    "snooze_ack_review_deadline",
    "clear_ack_review_deadline",
    "set_dataset_archived",
    "set_ack_aggregate_deviation_cap",
    "ack_review_queue",
    "near_ceiling_acknowledgements",
    "upcoming_ack_expiries",
    "latest_warning_groups",
]


def test_ack_names_reexported_identically():
    for name in ACK_NAMES:
        assert getattr(store, name) is getattr(acks, name), name


def test_ack_constants_reexported():
    assert store.ACK_SCOPES == ("next_delivery", "days_30",
                                "until_contract_change")
    assert store.MAX_ACTIVE_ACKNOWLEDGEMENTS == 100
    assert store.REFILL_SLOT_ORPHAN_DAYS == 180


def test_ack_round_trip_through_store(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    import monitor

    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "ek-owner", "x")
    contract = {
        "name": "orders",
        "columns": [
            {"name": "channel", "type": "string",
             "allowed": ["web", "store"],
             "severity_rules": {"allowed": "warning"}},
        ],
    }
    did = store.create_dataset(db, uid, "orders", contract)
    monitor.execute_run(
        db, store.get_dataset(db, did), "channel\npartner\n",
        "orders.csv", source="manual")
    ack_id, error = store.create_warning_acknowledgement(
        db, did, uid, column_name="channel", rule="allowed",
        value="partner")
    assert error is None and ack_id
    listed = store.list_warning_acknowledgements(db, did, uid)
    assert [a["id"] for a in listed] == [ack_id]
    assert store.revoke_warning_acknowledgement(db, ack_id, did, uid)
