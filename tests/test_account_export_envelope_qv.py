"""Track QV pins: the account export envelope assembly lives in
account_export_envelope and is re-exported identically through
account_export. The envelope shape, key order, truncation summary
cap, and the export_dataset_id quirk are unchanged."""

import pickle
import subprocess
import sys

import account_export
import account_export_envelope as leaf
import store
import timeutil

EXPECTED_KEY_ORDER = [
    "export_schema_version", "export_dataset_id",
    "truncation_summary_scope", "truncation_summary_truncated",
    "truncation_summary_omitted", "export_range", "export_pages",
    "export_page_sizes", "truncation_summary", "any_truncated",
    "measurement_events", "measurement_events_total",
    "measurement_events_included", "measurement_events_truncated",
    "audit_log", "audit_log_total", "audit_log_included",
    "audit_log_truncated", "audit_log_included_range",
    "support_messages", "support_messages_total",
    "support_messages_included", "support_messages_truncated",
    "support_replies", "support_replies_total",
    "support_replies_included", "support_replies_truncated",
    "beta_acceptances", "beta_acceptances_status",
    "beta_acceptances_note", "pilot_record", "exported_at",
    "account", "workspace", "api_keys", "datasets",
    "datasets_total", "datasets_included", "datasets_truncated",
]


def _page_of(name):
    return 1


def _sections(**overrides):
    base = dict(
        dataset_id=None,
        truncation_summary=[],
        since=None,
        until=None,
        page_of=_page_of,
        measurement_events=[],
        events_total=0,
        audit_log=[],
        audit_total=0,
        support_messages=[],
        support_total=0,
        support_replies=[],
        reply_total=0,
        beta_acceptances=[],
        beta_acceptances_status="none",
        pilot_record=None,
        user={"id": 7, "username": "qv"},
        workspace=None,
        api_keys=[],
        datasets=[],
        datasets_total=0,
    )
    base.update(overrides)
    return base


def test_reexport_identity():
    assert account_export.build_export_envelope is (
        leaf.build_export_envelope)


def test_module_home():
    assert leaf.build_export_envelope.__module__ == (
        "account_export_envelope")


def test_clock_identity():
    assert leaf._utc_now is timeutil.utc_now_iso
    assert leaf._utc_now is account_export._utc_now


def test_leaf_isolation_subprocess():
    code = (
        "import account_export_envelope, sys; "
        "assert 'account_export' not in sys.modules, sys.modules.keys()"
    )
    subprocess.run([sys.executable, "-c", code], check=True,
                   capture_output=True, text=True)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf.build_export_envelope)
    assert pickle.loads(blob) is leaf.build_export_envelope


def test_pickle_by_reexport_path():
    blob = pickle.dumps(account_export.build_export_envelope)
    assert pickle.loads(blob) is leaf.build_export_envelope


def test_envelope_key_order_and_shape():
    result = leaf.build_export_envelope(**_sections())
    keys = [k for k in result if k in EXPECTED_KEY_ORDER]
    assert keys == EXPECTED_KEY_ORDER
    assert result["export_schema_version"] == 5
    # The deliberate quirk: no dataset included, so the caller
    # parameter (None here) comes back unchanged.
    assert result["export_dataset_id"] is None
    assert result["any_truncated"] is False
    assert result["audit_log_included_range"] is None
    assert result["account"] == {"id": 7, "username": "qv"}
    assert result["workspace"] is None


def test_envelope_dataset_id_passthrough():
    result = leaf.build_export_envelope(**_sections(dataset_id=42))
    assert result["export_dataset_id"] == 42


def test_envelope_truncation_cap():
    summary = [{"list": f"l{i}"} for i in range(1005)]
    result = leaf.build_export_envelope(
        **_sections(truncation_summary=summary))
    assert result["truncation_summary_truncated"] is True
    assert result["truncation_summary_omitted"] == 5
    assert len(result["truncation_summary"]) == 1000
    assert result["any_truncated"] is True


def test_envelope_audit_range():
    log = [{"created_at": "2026-01-02"}, {"created_at": "2026-01-01"}]
    result = leaf.build_export_envelope(
        **_sections(audit_log=log, audit_total=3))
    assert result["audit_log_included_range"] == {
        "oldest_included_at": "2026-01-01",
        "newest_included_at": "2026-01-02",
    }
    assert result["audit_log_truncated"] is True
    assert result["audit_log_included"] == 2


def test_export_account_round_trip(tmp_path):
    db_path = str(tmp_path / "qv.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "qvuser", "unused-hash")
    result = store.export_account(db_path, user_id)
    assert result["export_schema_version"] == 5
    assert result["account"]["username"] == "qvuser"
    assert result["export_dataset_id"] is None
    assert result["datasets"] == []
    assert result["datasets_total"] == 0
    assert store.export_account(db_path, user_id + 999) is None


def test_patch_seam_through_account_export(tmp_path, monkeypatch):
    db_path = str(tmp_path / "qv2.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "qvuser2", "unused-hash")
    monkeypatch.setattr(
        account_export, "build_export_envelope",
        lambda *args, **kwargs: {"sentinel": kwargs["dataset_id"]})
    assert account_export.export_account(db_path, user_id) == {
        "sentinel": None}
