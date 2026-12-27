"""Track EF pins: one shared SQLite connection factory.

Before the refactor ten call sites opened connections directly and
the pilot/support connection had no busy timeout and no foreign-key
enforcement. These pins prove every application connection now
carries the standard per-connection settings, row types are
preserved per caller, and no application module opens sqlite3
directly anymore.
"""

import pathlib
import sqlite3

import dbconn
import events
import mailer
import monitor
import pilot
import store

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_MODULES = [
    "app.py", "app_secret_config.py", "auth.py", "checker.py", "checker_contracts.py", "checker_parsing.py", "checker_inference.py", "checker_sanitize.py", "checker_sanitize_cross.py", "checker_routes.py", "checker_run_check.py", "checker_save_routes.py", "public_pages.py", "checker_templates.py", "examples_operations.py", "digest.py", "edge.py", "edge_errors.py", "edge_peer.py", "edge_rate_limit.py",
    "checker_check_routes.py",
    "engine.py", "violation_counts.py", "violation_counts_reallocate.py", "violation_metadata.py", "column_value_checks.py", "events.py", "events_init_schema.py", "events_schema.py", "mailer.py", "mail_probe_key.py", "mail_config.py", "mail_circuit.py", "mail_circuit_outcome.py", "mail_circuit_probe.py", "mail_circuit_reset.py", "mail_caps.py", "mail_reserve.py", "mail_send_counters.py", "mail_usage.py", "mail_guard_state.py", "mail_dispatch.py", "mail_send.py", "monitor.py", "monitor_alert_wrappers.py", "monitor_scheduler_wrappers.py", "rename_transition_alerts.py", "pilot.py", "pilot_acceptance.py", "pilot_dashboard_routes.py", "pilot_terms_routes.py",
    "checker_example_routes.py",
    "checker_suggest.py",
    "checker_table.py",
    "email_alert_dispatch.py",
    "checker_templates_backoffice.py",
    "checker_templates_items.py",
    "checker_templates_gusto.py",
    "checker_templates_klaviyo.py",
    "checker_templates_netsuite.py",
    "checker_templates_accounting.py",
    "checker_templates_accounting_checks.py",
    "checker_templates_crm.py",
    "checker_templates_mailchimp.py",
    "checker_templates_core.py",
    "checker_templates_journal.py",
    "checker_templates_shopify.py",
    "checker_templates_woo.py",
    "checker_gate.py", "measurement_hooks.py", "measurement_routes.py", "measurement_render.py", "measurement_context.py",
    "measurement_response.py",
    "recurring.py", "store.py", "trust.py", "trust_helpers.py", "trust_account_routes.py", "trust_account_export_routes.py", "trust_clone_routes.py", "trust_dataset_routes.py", "trust_edit_routes.py", "trust_email_routes.py", "admin_ops.py",
    "trust_reset_routes.py",
    "ingest_account.py",
    "ingest_read.py",
    "jobqueue_claim.py",
    "ingest_admission.py",
    "account_page_routes.py",
    "admin_ops_actions.py",
    "admin_ops_reauth.py",
    "admin_ops_reauth_responses.py",
    "admin_ops_retry_form.py",
    "admin_ops_note.py",
    "admin_ops_note_sections.py",
    "admin_ops_note_backup.py",
    "admin_ops_note_backfill.py",
    "admin_ops_note_overlap.py",
    "admin_ops_note_purge.py",
    "admin_ops_note_previous.py",
    "admin_ops_note_override.py",
    "admin_ops_note_sighting.py",
    "admin_ops_note_mail.py",
    "support_route_guards.py", "support_routes.py", "support_routes_register.py", "support_draft_purge.py", "support_schema.py", "support_schema_beta.py", "support_schema_tables.py",
    "support_user_routes.py",
    "support_helpers.py",
    "audit_events.py",
    "support_drafts.py",
    "support_draft_carry.py",
    "support_draft_display.py",
    "support_draft_focus.py",
    "support_draft_preview.py",
    "support_draft_redaction.py",
    "support_draft_discard.py",
    "support_draft_parking.py",
    "support_draft_versioning.py",
    "support_notes.py", "parsers.py", "csv_parsing.py", "text_intake.py", "decimal_commas.py", "json_parsers.py", "json_object_stream.py", "json_sniff.py", "json_key_precheck.py", "json_cell_values.py", "xlsx_parsers.py",
    "parser_caps.py", "cross_rules.py",
    "cross_evaluate.py",
    "cross_row_rules.py",
    "cross_core.py",
    "webhook_guards.py", "webhook_admission.py", "webhook_hourly.py",
    "webhook_hourly_store.py",
    "webhook_hourly_backfill.py",
    "webhook_breaker.py",
    "webhook_breaker_outcome.py",
    "webhook_breaker_outcome_record.py",
    "webhook_breaker_failure.py",
    "webhook_breaker_mirror.py",
    "webhook_breaker_probe.py",
    "webhook_queue.py",
    "primitives.py", "alerts.py",
    "alerts_freshness.py",
    "ack_alert_lifecycle.py", "ack_alert_dispatch.py",
    "ack_review_deadline_alerts.py",
    "ack_routes.py", "ack_cap_routes.py", "ack_group_rename_routes.py", "ack_review_routes.py", "ack_action_routes.py",
    "scheduler.py", "scheduler_purges.py",
    "scheduler_secret_alert.py", "scheduler_secret_alert_message.py", "scheduler_due.py",
    "builder_routes.py", "builder_infer_routes.py", "builder_infer_render.py",
    "builder_new_routes.py",
    "builder_new_refusal.py",
    "builder_new_origin.py",
    "builder_new_get.py",
    "route_helpers.py",
    "builder_forms.py", "builder_contract_parse.py", "builder_prefill.py", "builder_cross_forms.py",
    "builder_cross_parse.py",
    "builder_cross_parse_kinds.py",
    "builder_cross_options.py",
    "builder_list_forms.py",
    "builder_rule_rows.py",
    "secret_tokens.py", "secret_guard.py",
    "create_tokens.py", "create_token_keys.py",
    "create_token_fingerprints.py",
    "create_token_pending.py",
    "create_token_claims.py",
    "create_token_signing.py",
    "previous_secret.py",
    "netguard_resolve.py", "netguard_transport.py", "netguard_fetch.py",
    "previous_secret_sightings.py",
    "previous_secret_window.py",
    "previous_secret_corrections.py",
    "previous_secret_snooze.py",
    "auth_rate_limiter.py",
    "auth_register.py", "auth_routes.py", "dashboard_routes.py", "dashboard_home_routes.py", "contract_io_routes.py", "contract_export_route.py", "contract_import_parse.py", "run_routes.py",
    "account_export.py", "account_export_sections.py",
    "account_export_envelope.py",
    "account_export_dataset.py",
    "account_export_dataset_acks.py",
    "account_export_dataset_runs.py",
    "account_export_dataset_versions.py",
    "account_export_truncation.py",
    "account_export_user_sections.py",
    "account_delete.py", "export_caps.py",
    "support_admin_notes.py",
    "support_admin_note_corrects.py",
    "mcp_server.py", "mcp_tools.py", "mcp_rpc.py", "mcp_read_tools.py",
    "support_inbox.py",
    "onboarding_sample.py",
    "support_fallback.py",
    "support_fallback_history.py",
    "support_inbox_core.py",
    "support_inbox_salt.py",
    "support_inbox_writes.py",
    "support_inbox_thread_version.py",
    "support_inbox_paging.py",
    "support_admin_drafts.py",
    "support_admin_draft_restore.py",
    "support_admin_thread.py",
    "support_admin_list.py",
    "support_admin_list_query.py",
    "support_admin_list_drafts.py",
    "support_admin_list_rows.py",
    "datasets.py", "ack_core.py", "ack_growth.py", "ack_cadence.py", "ack_deviation.py",
    "ack_core_exports.py",
    "dataset_digest.py",
    "dataset_render.py",
    "contracts.py", "contract_clone.py", "contract_allowed.py", "ack_allocation.py", "ack_allocation_exports.py", "ack_refill.py",
    "ack_matched_counts.py",
    "webhook_email_tags.py", "dataset_tags.py", "email_tokens.py", "email_token_lifecycle.py", "email_alert_claims.py",
    "user_timezone.py", "webhook_log.py",
    "keys_share.py",
    "ack_matcher.py", "ack_active.py",
    "ack_matcher_sections.py", "ack_matcher_finalize.py",
    "ack_matcher_count_cap.py",
    "ack_matcher_deviation_cap.py",
    "ack_matcher_deviation_refill.py",
    "ack_matcher_factory.py",
    "ack_matcher_admission.py",
    "ack_matcher_attributes.py",
    "ack_matcher_grouping.py",
    "ack_matcher_guards.py",
    "ack_matcher_backfill.py",
    "ack_matcher_finalize_setup.py",
    "ack_matcher_excess_setup.py",
    "ack_matcher_exports.py",
    "ack_lifecycle_exports.py",
    "ack_matcher_excess.py",
    "ack_matcher_credit.py",
    "ack_lifecycle.py", "ack_review.py", "ack_review_deadline.py", "ack_queues.py", "ack_latest_groups.py",
    "ack_archive.py",
    "ack_provisional.py", "ack_provisional_adjust.py", "ack_provisional_confirm.py", "ack_provisional_expiry.py", "ack_provisional_alerts.py",
    "ack_backfill.py",
    "ack_backfill_record.py",
    "users_accounts.py", "users_settings.py", "ack_create.py", "ack_create_exports.py", "ack_create_perform.py", "ack_create_measure.py", "ack_create_insert.py",
    "dataset_settings.py",
    "ack_create_sections.py", "ack_create_validate.py",
    "ack_deviation_bounds.py",
    "ack_attribution.py",
    "ack_list_revoke.py",
    "ack_ceiling.py", "ack_next_delivery.py", "ack_renewal.py",
    "ack_ceiling_exports.py",
    "ack_schema_exports.py",
    "ack_alert_exports.py",
    "store_init.py", "store_init_core.py", "store_init_usernames.py", "trust_migration.py",
    "recurring_schema.py",
    "recurring_partials.py",
    "run_history.py", "run_summaries.py", "ack_alerts.py", "ack_schema.py", "ack_schema_genesis.py", "ack_schema_refill_slots.py",
    "cross_aggregate.py",
    "cross_aggregate_sum.py",
    "cross_group.py",
    "cross_group_count_band.py",
    "cross_group_unique.py",
    "cross_group_failures.py",
    "cross_group_helpers.py",
    "cross_rename.py",
    "cross_descriptions.py",
    "cross_validation.py",
    "cross_validation_kinds.py",
    "cross_validation_count_bands.py",
    "cross_validation_helpers.py",
    "expected_groups.py",
    "expected_group_validation.py",
    "schedules_alerts.py",
    "alerts_inbox.py",
    "webhook_delivery.py",
    "webhook_worker.py",
    "webhook_test_send.py",
    "webhook_delivery_core.py",
    "webhook_job_exec.py",
    "webhook_payload.py",
    "dataset_detail_routes.py",
    "dataset_tag_routes.py",
    "dataset_action_routes.py",
    "dataset_run_routes.py",
    "dataset_crud.py",
    "dataset_create.py",
    "dataset_last_csv.py",
    "dataset_pattern.py",
    "dataset_read.py",
    "run_read.py",
    "run_save.py",
    "run_execution.py",
    "recurring_helpers.py", "share_links.py", "share_access.py", "share_downloads.py",
    "contract_validation.py",
    "contract_shape.py",
    "contract_semantics.py",
    "row_validation.py",
    "signing_crypto.py",
    "events_report.py",
    "events_report_snapshot.py",
    "events_report_actors.py",
    "events_report_decision.py",
    "events_report_eligible.py",
    "events_report_funnel.py",
    "events_report_load.py",
    "events_report_headlines.py",
    "events_report_archive.py",
    "events_report_pilots.py",
    "events_report_stages.py",
    "events_report_window.py",
    "events_buckets.py",
    "events_sanitize.py",
    "guard_metadata.py",
    "signing_purge.py",
    "signing_purge_meta.py",
    "signing_purge_claim.py",
    "signing_purge_meta_read.py",
    "signing_purge_status.py",
    "signing_overlap_counts.py",
    "signing_read.py",
    "signing_writes.py",
    "signing_transitions.py",
    "group_rename_transitions.py",
    "group_rename_transition_complete.py",
    "recurring_settings.py",
    "recurring_schedule_fields.py",
    "recurring_fetch.py",
    "group_rename_suggestions.py",
    "group_rename_review.py",
    "group_rename_version_write.py",
    "group_rename_lookup.py",
    "group_rename_apply.py",
    "group_rename_transition_span.py",
    "group_rename_dismiss.py",
    "group_rename_dry_run.py",
    "reauth_audit.py",
    "reauth_inflight.py",
    "reauth_limiter.py",
    "reauth_reservations.py",
    "reauth_sighting_schema.py",
    "events_account.py",
    "events_record.py",
    "events_contract_run.py",
    "events_pilot.py",
    "webhook_signing_routes.py",
    "webhook_signing_step_up.py",
    "redos_escapes.py",
    "redos_parser.py",
    "redos_parser_classquant.py",
    "redos_errors.py",
    "redos_firstsets.py",
    "print_qr_codewords.py",
    "print_qr_matrix.py",
    "print_qr_placement.py",
    "print_qr_format.py",
]


def _pragmas(conn):
    return {
        "busy_timeout": conn.execute(
            "PRAGMA busy_timeout").fetchone()[0],
        "foreign_keys": conn.execute(
            "PRAGMA foreign_keys").fetchone()[0],
        "synchronous": conn.execute(
            "PRAGMA synchronous").fetchone()[0],
    }


def test_factory_applies_standard_pragmas(tmp_path):
    conn = dbconn.connect(str(tmp_path / "a.db"))
    try:
        assert _pragmas(conn) == {
            "busy_timeout": 5000, "foreign_keys": 1, "synchronous": 1}
        conn.execute("CREATE TABLE t (id INTEGER, name TEXT)")
        conn.execute("INSERT INTO t VALUES (1, 'x')")
        row = conn.execute("SELECT id, name FROM t").fetchone()
        assert isinstance(row, sqlite3.Row)
        assert row["name"] == "x"
    finally:
        conn.close()


def test_factory_tuple_rows_preserved(tmp_path):
    conn = dbconn.connect(str(tmp_path / "b.db"), rows=False)
    try:
        assert _pragmas(conn)["busy_timeout"] == 5000
        conn.execute("CREATE TABLE t (pool TEXT, attempts INTEGER)")
        conn.execute("INSERT INTO t VALUES ('total', 3)")
        rows = conn.execute("SELECT pool, attempts FROM t").fetchall()
        assert dict(rows) == {"total": 3}
    finally:
        conn.close()


def test_store_events_pilot_connections_all_guarded(tmp_path):
    db = str(tmp_path / "c.db")
    store.init_db(db)
    # store/events keep synchronous NORMAL under WAL; pilot keeps
    # the FULL default it ran with before the refactor.
    expected = {
        store._connect: 1, events.connect: 1, pilot._connect: 2}
    for opener, synchronous in expected.items():
        conn = opener(db)
        try:
            assert _pragmas(conn) == {
                "busy_timeout": 5000, "foreign_keys": 1,
                "synchronous": synchronous}, opener
        finally:
            conn.close()


def test_pilot_connection_enforces_foreign_keys(tmp_path):
    db = str(tmp_path / "d.db")
    store.init_db(db)
    conn = pilot._connect(db)
    try:
        conn.execute(
            "CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE child (id INTEGER PRIMARY KEY, "
            "parent_id INTEGER REFERENCES parent(id))")
        try:
            conn.execute(
                "INSERT INTO child (id, parent_id) VALUES (1, 999)")
            raised = False
        except sqlite3.IntegrityError:
            raised = True
        assert raised
    finally:
        conn.close()


def test_no_application_module_opens_sqlite_directly():
    for name in APP_MODULES:
        text = (ROOT / name).read_text()
        assert "sqlite3.connect" not in text, name
    assert "sqlite3.connect" in (ROOT / "dbconn.py").read_text()


def test_mailer_monitor_connections_guarded_tuple_rows(tmp_path):
    db = str(tmp_path / "e.db")
    mailer.set_db_path(db)
    try:
        conns = [mailer._circuit_conn(),
                 monitor._circuit_conn(db),
                 monitor._hourly_guard_conn(db)]
        for conn in conns:
            try:
                assert _pragmas(conn) == {
                    "busy_timeout": 5000, "foreign_keys": 1,
                    "synchronous": 2}
                row = conn.execute("SELECT 1, 2").fetchone()
                assert type(row) is tuple
            finally:
                conn.close()
    finally:
        mailer.set_db_path(None)


def test_factory_rejects_unknown_synchronous(tmp_path):
    try:
        dbconn.connect(str(tmp_path / "f.db"), synchronous="OFF")
        raised = False
    except ValueError:
        raised = True
    assert raised
