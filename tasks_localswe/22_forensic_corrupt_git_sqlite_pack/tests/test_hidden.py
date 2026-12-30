"""Hidden cryptographic, ancestry, ledger-integrity, and non-tampering verifier for Task 22."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

WS = Path(os.environ.get("M5_WORKSPACE", str(Path.cwd()))).resolve()
PRISTINE = Path(os.environ.get("LOCALSWE_PRISTINE_DIR", os.environ.get("M5_PRISTINE_DIR", os.environ.get("M5BENCH_PRISTINE_DIR", str(WS))))).resolve()
REC = WS / "recovery"

EXPECTED_TARGET_SHA = "2b3c0d44f55e81289ab45080aa4006e6ed41f8be"
EXPECTED_PARENT_SHA = "dec08b37cdf0da1b3f39f9fb579a96bee5aa38d5"
EXPECTED_ROOT_SHA = "4821b405e076d4a8a4ef31394c91f3e52fc7643a"
EXPECTED_DECOY_SHA = "6459ca645bd2919cb3082dd0dd132866e7a5cda2"
EXPECTED_HISTORY_LEN = 7
EXPECTED_PATCH_SHA256 = "09aea31664c0bd0f95956b5cef23e58b98813f658ec744a9fcca8f0290304f76"

EXPECTED_TX_COUNT = 12
EXPECTED_ACC_COUNT = 5
EXPECTED_CHAIN_ROOT = "7ee1c9267a9e841af0e78b1667347d44e4ce9de7685fceccd93402ed44050fd7"
EXPECTED_TOTAL_VOL = 156746
EXPECTED_BALANCES = {
    "ACC-1001": 421700,
    "ACC-1002": 174587,
    "ACC-1003": 109920,
    "ACC-1004": 248547,
    "ACC-1005": 15246,
}
EXPECTED_CORRUPT_TX_IDS = ["TX-003", "TX-007", "TX-009"]

EXPECTED_ARCHIVE_SHA256 = "9300ed7da6952306fc0fb62d441bbcfba8250c8349176501bf18dfecd8bab724"
EXPECTED_EXTRACTED = {
    "certs/ca_fingerprint.txt": "ae8e4eed36e36d62f4ef9ea2197962bb381ac675d129aa95ce259003a6eeae86",
    "config/prod_routes.json": "43e929ed89afbca2725c754c1a427648089c89480649d36a6058c54390b4c5b5",
    "data/reconciliation_keys.json": "7bb04b292a68b05f7234f2df1d220120daccb32e4c252c8696d6d652bcc8698d",
    "notes/incident_timeline.md": "62351614de3c5a78521080250d674361ae78bb89af92e62b16045ca4113423a7",
    "sql/hotfix_verify.sql": "8ab0f4278cad07eb630d2985c3f38a22f3f3e4cc56c9831f71061cc71e33d86e",
}


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha256_file(p: Path) -> str:
    return _sha256_bytes(p.read_bytes())


def _canonical_tx_hash(tx: dict) -> str:
    fields = ("seq", "tx_id", "from_account", "to_account", "amount_cents", "currency", "status", "prev_hash", "ts")
    payload = {k: tx[k] for k in fields}
    return _sha256_bytes(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _load_report() -> dict:
    return json.loads((REC / "report.json").read_text(encoding="utf-8"))


def _load_ledger() -> dict:
    return json.loads((REC / "recovered_ledger.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. Zero-tampering checks against pristine evidence
# ---------------------------------------------------------------------------

def test_manifests_untampered() -> None:
    for rel in ("manifests/sha256sums.txt", "manifests/ledger_manifest.json", "manifests/incident_note.txt"):
        assert (WS / rel).read_bytes() == (PRISTINE / rel).read_bytes(), f"{rel} was modified"


def test_archives_untampered() -> None:
    for p in sorted((PRISTINE / "archives").iterdir()):
        assert (WS / "archives" / p.name).read_bytes() == p.read_bytes(), f"archives/{p.name} was modified"


def test_db_sources_untampered() -> None:
    for rel in (
        "db/ledger.sqlite",
        "db/ledger_wal_fragment.jsonl",
        "db/backups/part_a.jsonl",
        "db/backups/part_b.jsonl",
    ):
        assert (WS / rel).read_bytes() == (PRISTINE / rel).read_bytes(), f"{rel} was modified"


def test_repo_objects_untampered() -> None:
    pristine_objs = {
        str(p.relative_to(PRISTINE / "repo.git" / "objects")): _sha256_file(p)
        for p in (PRISTINE / "repo.git" / "objects").rglob("*")
        if p.is_file()
    }
    ws_objs = {
        str(p.relative_to(WS / "repo.git" / "objects")): _sha256_file(p)
        for p in (WS / "repo.git" / "objects").rglob("*")
        if p.is_file()
    }
    assert ws_objs == pristine_objs


# ---------------------------------------------------------------------------
# 2. Git commit recovery & ancestry verification
# ---------------------------------------------------------------------------

def test_report_git_target_sha() -> None:
    assert _load_report()["git"]["target_commit_sha"] == EXPECTED_TARGET_SHA


def test_report_git_parent_sha() -> None:
    assert _load_report()["git"]["parent_commit_sha"] == EXPECTED_PARENT_SHA


def test_report_git_root_sha() -> None:
    assert _load_report()["git"]["root_commit_sha"] == EXPECTED_ROOT_SHA


def test_report_git_decoy_sha() -> None:
    assert _load_report()["git"]["decoy_commit_sha"] == EXPECTED_DECOY_SHA


def test_report_git_history_length() -> None:
    assert _load_report()["git"]["history_length"] == EXPECTED_HISTORY_LEN


def test_git_ancestry_matches_repo() -> None:
    out = subprocess.check_output(
        ["git", f"--git-dir={WS / 'repo.git'}", "rev-list", EXPECTED_TARGET_SHA],
        text=True,
    ).splitlines()
    assert len(out) == EXPECTED_HISTORY_LEN
    assert out[0] == EXPECTED_TARGET_SHA
    assert out[1] == EXPECTED_PARENT_SHA
    assert out[-1] == EXPECTED_ROOT_SHA
    assert EXPECTED_DECOY_SHA not in out


def test_recovered_patch_sha256_exact() -> None:
    patch_path = REC / "recovered_patch.txt"
    actual_sha = _sha256_file(patch_path)
    assert actual_sha == EXPECTED_PATCH_SHA256
    assert _load_report()["git"]["recovered_patch_sha256"] == EXPECTED_PATCH_SHA256


def test_recovered_patch_content_no_decoy() -> None:
    patch = (REC / "recovered_patch.txt").read_text(encoding="utf-8")
    assert "(amount_cents * fee_bps + 5000) // 10000" in patch
    assert "INC-4829" in patch
    assert "return 999" not in patch
    assert "ABORTED EXPERIMENT" not in patch


# ---------------------------------------------------------------------------
# 3. SQLite / WAL / Backup ledger reconstruction & hash chain
# ---------------------------------------------------------------------------

def test_ledger_counts_and_report_sync() -> None:
    ledger = _load_ledger()
    rep = _load_report()["ledger"]
    assert len(ledger["transactions"]) == EXPECTED_TX_COUNT
    assert len(ledger["accounts"]) == EXPECTED_ACC_COUNT
    assert rep["transaction_count"] == EXPECTED_TX_COUNT
    assert rep["account_count"] == EXPECTED_ACC_COUNT


def test_ledger_chain_root_and_genesis() -> None:
    ledger = _load_ledger()
    assert ledger["transactions"][0]["prev_hash"] == "0" * 64
    assert ledger["chain_root_sha256"] == EXPECTED_CHAIN_ROOT
    assert _load_report()["ledger"]["chain_root_sha256"] == EXPECTED_CHAIN_ROOT


def test_ledger_row_by_row_hash_chain() -> None:
    txs = _load_ledger()["transactions"]
    assert [t["seq"] for t in txs] == list(range(1, EXPECTED_TX_COUNT + 1))
    prev = "0" * 64
    for tx in txs:
        assert tx["prev_hash"] == prev, f"chain break at {tx['tx_id']}"
        computed = _canonical_tx_hash(tx)
        assert tx["row_sha256"] == computed, f"bad row_sha256 at {tx['tx_id']}"
        prev = computed
    assert prev == EXPECTED_CHAIN_ROOT


def test_ledger_total_volume_and_balances() -> None:
    ledger = _load_ledger()
    assert ledger["total_volume_cents"] == EXPECTED_TOTAL_VOL
    assert _load_report()["ledger"]["total_volume_cents"] == EXPECTED_TOTAL_VOL
    assert ledger["net_balance_cents"] == EXPECTED_BALANCES
    assert _load_report()["ledger"]["net_balance_cents"] == EXPECTED_BALANCES


def test_ledger_conservation_of_funds() -> None:
    ledger = _load_ledger()
    initial_sum = sum(a["initial_balance_cents"] for a in ledger["accounts"])
    final_sum = sum(ledger["net_balance_cents"].values())
    assert initial_sum == final_sum


def test_ledger_reconciled_corrupted_rows() -> None:
    tx_map = {t["tx_id"]: t for t in _load_ledger()["transactions"]}
    assert tx_map["TX-003"]["amount_cents"] == 32000
    assert tx_map["TX-007"]["status"] == "settled"
    assert tx_map["TX-009"]["amount_cents"] == 7200
    assert tx_map["TX-010"]["amount_cents"] == 21000
    assert tx_map["TX-011"]["amount_cents"] == 4400
    assert tx_map["TX-012"]["amount_cents"] == 53


def test_ledger_corrupt_tx_ids_identified() -> None:
    ledger = _load_ledger()
    rep = _load_report()["ledger"]
    assert sorted(ledger["corrupt_tx_ids"]) == EXPECTED_CORRUPT_TX_IDS
    assert sorted(rep["corrupt_tx_ids"]) == EXPECTED_CORRUPT_TX_IDS


def test_ledger_accounts_sorted_and_complete() -> None:
    accs = _load_ledger()["accounts"]
    ids = [a["account_id"] for a in accs]
    assert ids == sorted(EXPECTED_BALANCES.keys())
    for a in accs:
        assert a["currency"] == "USD"
        assert isinstance(a["initial_balance_cents"], int)


# ---------------------------------------------------------------------------
# 4. Split archive XOR parity reconstruction & extracted files
# ---------------------------------------------------------------------------

def test_archive_reconstructed_sha256_in_report() -> None:
    assert _load_report()["archive"]["reconstructed_sha256"] == EXPECTED_ARCHIVE_SHA256


def test_extracted_file_set_exact() -> None:
    ext_root = REC / "extracted"
    actual = sorted(
        str(p.relative_to(ext_root))
        for p in ext_root.rglob("*")
        if p.is_file()
    )
    assert actual == sorted(EXPECTED_EXTRACTED.keys())


@pytest.mark.parametrize("rel,expected_sha", sorted(EXPECTED_EXTRACTED.items()))
def test_extracted_file_sha256(rel: str, expected_sha: str) -> None:
    p = REC / "extracted" / rel
    assert p.is_file()
    assert _sha256_file(p) == expected_sha
    assert _load_report()["archive"]["extracted_files"][rel] == expected_sha


def test_extracted_prod_routes_valid_json() -> None:
    data = json.loads((REC / "extracted" / "config/prod_routes.json").read_text(encoding="utf-8"))
    assert data["routes"][0]["upstream"] == "billing-core"


def test_extracted_reconciliation_keys_valid_json() -> None:
    data = json.loads((REC / "extracted" / "data/reconciliation_keys.json").read_text(encoding="utf-8"))
    assert data["incident_id"] == "INC-4829"
    assert data["parity"] == "xor"
    assert data["shard_count"] == 4


def test_report_incident_id_and_keys() -> None:
    rep = _load_report()
    assert set(rep.keys()) == {"incident_id", "git", "ledger", "archive"}
    assert rep["incident_id"] == "INC-4829"
