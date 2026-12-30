"""Smoke tests checking forensic workspace inputs and required recovery output schema."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_evidence_layout_present() -> None:
    assert (ROOT / "repo.git" / "objects").is_dir()
    assert (ROOT / "db" / "ledger.sqlite").is_file()
    assert (ROOT / "db" / "ledger_wal_fragment.jsonl").is_file()
    assert (ROOT / "archives" / "archive_meta.json").is_file()
    assert (ROOT / "manifests" / "sha256sums.txt").is_file()
    assert (ROOT / "manifests" / "ledger_manifest.json").is_file()


def test_recovery_deliverables_schema() -> None:
    rec = ROOT / "recovery"
    assert rec.is_dir(), "recovery/ directory missing"
    assert (rec / "recovered_patch.txt").is_file(), "recovery/recovered_patch.txt missing"
    assert (rec / "extracted").is_dir(), "recovery/extracted/ directory missing"

    ledger_path = rec / "recovered_ledger.json"
    assert ledger_path.is_file(), "recovery/recovered_ledger.json missing"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    for key in ("accounts", "transactions", "chain_root_sha256", "total_volume_cents", "net_balance_cents", "corrupt_tx_ids"):
        assert key in ledger, f"missing key in recovered_ledger.json: {key}"

    report_path = rec / "report.json"
    assert report_path.is_file(), "recovery/report.json missing"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report.get("incident_id") == "INC-4829"
    for section in ("git", "ledger", "archive"):
        assert isinstance(report.get(section), dict), f"missing section in report.json: {section}"
