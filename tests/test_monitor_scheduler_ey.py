"""Track EY: scheduler slice extracted from monitor.

Private helpers re-export identically; public wrappers keep the
original signatures and pass monitor's current functions at call
time, so patching monitor.evaluate_freshness still reaches the
scheduler. Direct scheduler callers pass the injected functions.
"""

import inspect

import pytest

import monitor
import scheduler


def test_private_helpers_reexport_identically():
    for name in (
            "_add_minutes", "_retention_cleanup",
            "purge_support_drafts",
            "purge_expired_signing_overlaps",
            "retry_interrupted_signing_purge",
            "purge_ops_reauth_failures",
            "purge_previous_secret_sightings"):
        assert getattr(monitor, name) is getattr(
            scheduler, name), name


def test_wrappers_keep_original_signatures():
    assert list(inspect.signature(
        monitor.run_due_checks).parameters) == [
            "db_path", "now", "only_dataset_id"]
    assert list(inspect.signature(
        monitor.start_scheduler).parameters) == [
            "db_path", "interval_seconds"]


def test_scheduler_never_imports_monitor():
    source = inspect.getsource(scheduler)
    assert "import monitor" not in source
    assert scheduler.logger.name == "monitor"


def test_run_due_checks_round_trip(db):
    assert monitor.run_due_checks(
        db, now="2026-11-09T10:00:00+00:00") == []


@pytest.fixture
def db(tmp_path):
    import store

    path = str(tmp_path / "ey.db")
    store.init_db(path)
    return path
