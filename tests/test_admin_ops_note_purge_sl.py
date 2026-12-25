"""Track SL pins: the signing overlap purge visibility lines
and the age wording moved from admin_ops_note_overlap into the
admin_ops_note_purge leaf, re-exported by identity.
"""

import pickle
import subprocess
import sys

import admin_ops_note as note
import admin_ops_note_overlap as resident
import admin_ops_note_purge as leaf
import admin_ops_note_sections as sections
import store


def test_reexport_identity():
    assert resident._purge_lines is leaf._purge_lines
    assert resident._age_text is leaf._age_text


def test_overlap_lines_identity_chain_unchanged():
    assert resident._overlap_lines is sections._overlap_lines
    assert sections._overlap_lines is note._overlap_lines


def test_module_home():
    assert leaf._purge_lines.__module__ == "admin_ops_note_purge"
    assert leaf._age_text.__module__ == "admin_ops_note_purge"
    assert resident._overlap_lines.__module__ == \
        "admin_ops_note_overlap"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import admin_ops_note_purge; "
        "assert 'admin_ops_note_overlap' not in sys.modules; "
        "assert 'admin_ops_note_sections' not in sys.modules; "
        "assert 'store' not in sys.modules; "
        "print('isolated')")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=".")
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    assert pickle.loads(pickle.dumps(leaf._purge_lines)) is \
        leaf._purge_lines
    assert pickle.loads(pickle.dumps(leaf._age_text)) is \
        leaf._age_text


def test_age_text_round_trip():
    assert leaf._age_text(30) == "1 minute"
    assert leaf._age_text(300) == "5 minutes"
    assert leaf._age_text(3600) == "1 hour"
    assert leaf._age_text(7200) == "2 hours"
    assert leaf._age_text(86400) == "1 day"
    assert leaf._age_text(90061) == "1 day"
    assert leaf._age_text(172800) == "2 days"


def _status(**over):
    status = {
        "active": 2,
        "expired_pending": 1,
        "oldest_expired_age_seconds": 90061,
        "oldest_expired_until": "2026-12-20T10:11:12",
        "stuck": False,
        "heartbeat_stale": False,
        "no_expiry": 0,
        "interrupted": False,
        "in_progress": False,
        "last_purge_at": "2026-12-24T01:02:03",
        "last_purge_count": 3,
        "run_started_at": "2026-12-24T05:06:07",
        "run_purged": 5,
        "run_batches": 2,
        "run_retries": 1,
        "max_retries": 3,
        "retries_exhausted": False,
        "last_purge_age_seconds": 130000,
        "missed_by_purge": False,
        "degraded_time": False,
    }
    status.update(over)
    return status


def test_purge_lines_round_trip():
    lines = leaf._purge_lines(_status())
    assert lines == [
        "Webhook signing overlap purge: last completed "
        "2026-12-24 01:02 UTC and removed 3 expired secrets."]


def test_purge_lines_in_progress_and_no_expiry():
    lines = leaf._purge_lines(_status(
        in_progress=True, no_expiry=1, run_purged=1,
        run_batches=1))
    assert lines[1] == (
        "Webhook signing overlap purge: a run started "
        "2026-12-24 05:06 UTC is in progress and has removed "
        "1 expired secret in 1 batch so far.")
    assert lines[2] == (
        "Warning: 1 previous signing secret stored with no "
        "overlap end time, so the daily purge cannot expire "
        "it. Rotate or revoke signing on the affected dataset "
        "to clear the stored copy.")


def test_purge_lines_no_run_recorded():
    lines = leaf._purge_lines(_status(last_purge_at=None))
    assert lines == [
        "Webhook signing overlap purge: no run recorded yet; "
        "the daily purge records its time and count here after "
        "it first runs."]


def test_overlap_lines_fresh_db_round_trip(tmp_path):
    db_path = str(tmp_path / "fresh.db")
    store.init_db(db_path)
    lines = resident._overlap_lines(db_path)
    assert lines[0].startswith(
        "Webhook signing rotation overlaps: 0 active, "
        "0 expired awaiting the daily purge")
    assert lines[0].endswith(" No action needed.")
    assert lines[1].startswith("Webhook signing overlap purge:")


def test_overlap_lines_unavailable_round_trip(monkeypatch):
    monkeypatch.setattr(
        store, "signing_overlap_purge_status", lambda db: None)
    lines = resident._overlap_lines("unused.db")
    assert lines == [
        "Webhook signing rotation overlaps: counts "
        "unavailable; the signing table is missing, which "
        "needs operator attention."]


def test_patch_resident_binding_governs_overlap_lines(
        monkeypatch):
    monkeypatch.setattr(
        store, "signing_overlap_purge_status",
        lambda db: _status())
    monkeypatch.setattr(
        resident, "_purge_lines", lambda overlap: ["sentinel"])
    lines = resident._overlap_lines("unused.db")
    assert lines[-1] == "sentinel"
    assert len(lines) == 2


def test_patch_leaf_does_not_rebind_resident(monkeypatch):
    monkeypatch.setattr(
        store, "signing_overlap_purge_status",
        lambda db: _status())
    monkeypatch.setattr(
        leaf, "_purge_lines", lambda overlap: ["facade"])
    assert leaf._purge_lines(_status()) == ["facade"]
    lines = resident._overlap_lines("unused.db")
    assert "facade" not in lines
    assert lines[-1].startswith(
        "Webhook signing overlap purge: last completed")
