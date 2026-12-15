"""Track DZ: pilot rehearsal script and onboarding checklist."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_rehearsal():
    spec = importlib.util.spec_from_file_location(
        "pilot_rehearsal", ROOT / "scripts" / "pilot_rehearsal.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rehearsal_journey_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    module = _load_rehearsal()
    results = module.Rehearsal(str(tmp_path / "rehearsal.db")).run()
    failed = [r for r in results if not r["passed"]]
    assert not failed, failed
    names = [r["step"] for r in results]
    assert names == [
        "checker", "register-accept", "contract", "clean-delivery",
        "alert-rules", "bad-delivery", "duplicate-delivery",
        "messy-delivery", "share-link", "share-revoke",
        "in-app-alert",
        "late-delivery", "export",
    ]
    assert all(r["seconds"] >= 0 for r in results)
    assert all(r["detail"] for r in results)


def test_rehearsal_failure_injection_is_real():
    module = _load_rehearsal()
    # The bad file really breaks the contract three ways, and the
    # clean file really is clean, so the rehearsal assertions
    # cannot pass on a file that stopped being bad.
    assert "-4.00" in module.BAD
    assert module.BAD.count("\n2,") == 2
    assert "shipped" in module.BAD
    assert "-4.00" not in module.CLEAN
    assert module.CLEAN != module.BAD
    # Local only: no deployed target anywhere in the script.
    source = (ROOT / "scripts" / "pilot_rehearsal.py").read_text()
    assert "nip.io" not in source
    assert "https://" not in source


def test_rehearsal_json_report(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    module = _load_rehearsal()
    out = tmp_path / "report.json"
    # main() builds its own throwaway database.
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    assert module.main(["--json-out", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["passed"] is True
    assert len(report["steps"]) == 13
    blob = out.read_text()
    assert "rehearsal-password" not in blob
    assert "/share/" not in blob


def test_checklist_covers_acceptance_synthetic_alerts():
    text = (ROOT / "docs" / "pilot-onboarding-checklist.md").read_text()
    assert "pilot_rehearsal.py" in text
    assert "REHEARSAL OK" in text
    assert "two acceptance" in text
    assert "acceptance receipt" in text
    assert "Synthetic or anonymized only" in text
    assert "/pilot-data-terms" in text
    assert "in-app and by webhook" in text
    assert "email alerts are not enabled" in text
