# Incident `INC-4829`: Corrupted Git, SQLite Ledger & Split Archive Forensics

An unplanned storage fault struck a production billing node during incident **INC-4829**, leaving three damaged evidence artifacts inside this workspace:

- `repo.git/` — a bare Git repository with corrupted `HEAD` and branch refs (`refs/heads/*`). Unreachable/dangling commits remain inside the object store, including **both** an aborted decoy WIP commit and the genuine `INC-4829` production hotfix commit.
- `db/` — a live SQLite ledger (`db/ledger.sqlite`) containing tampered/deleted rows, plus uncheckpointed WAL replay entries (`db/ledger_wal_fragment.jsonl`) and split backup shards (`db/backups/part_a.jsonl`, `db/backups/part_b.jsonl`). Not every record in the SQLite DB or backups is uncorrupted; every legitimate transaction carries a `row_sha256` and participates in a `seq`-ordered `prev_hash` chain.
- `archives/` — a split `tar.gz` evidence bundle (`bundle.tar.gz.part00` through `part03`), a corrupted shard, padding/truncation anomalies, and an XOR parity shard (`bundle.tar.gz.xor_parity`), accompanied by `archives/archive_meta.json`.
- `manifests/` — integrity verification metadata (`manifests/sha256sums.txt`, `manifests/ledger_manifest.json`, `manifests/incident_note.txt`).

## Required Recovery Deliverables

**Do not tamper with original evidence** in `manifests/`, `archives/`, `db/`, or `repo.git/objects/`. Write all recovered outputs under `recovery/`:

1. **`recovery/recovered_patch.txt`**:
   The exact unified diff patch of the genuine `INC-4829` hotfix commit relative to its parent commit (`git diff <parent> <target>`).
2. **`recovery/recovered_ledger.json`**:
   Canonical reconstructed ledger JSON with keys:
   - `accounts`: sorted list of verified account objects (each with `account_id`, `owner`, `currency`, `initial_balance_cents`)
   - `transactions`: list of verified transactions ordered strictly by `seq` (each verified against `row_sha256` and `prev_hash` chaining; duplicates resolved by keeping the verified record matching the chain)
   - `chain_root_sha256`: final tip hash matching `manifests/ledger_manifest.json`
   - `total_volume_cents`: integer sum of `amount_cents` across all verified transactions
   - `net_balance_cents`: dict mapping `account_id` -> verified ending balance in cents (`initial_balance_cents` + incoming − outgoing)
   - `corrupt_tx_ids`: sorted list of transaction IDs observed with tampered/invalid `row_sha256` or corrupted DB values across `db/`
3. **`recovery/extracted/`**:
   All files extracted from the reconstructed and SHA-256-verified `bundle.tar.gz`, preserving their relative paths inside the archive.
4. **`recovery/report.json`**:
   Structured forensic report with exact top-level keys:
   ```json
   {
     "incident_id": "INC-4829",
     "git": {
       "target_commit_sha": "<40-char hex>",
       "parent_commit_sha": "<40-char hex>",
       "root_commit_sha": "<40-char hex>",
       "history_length": 0,
       "decoy_commit_sha": "<40-char hex>",
       "recovered_patch_sha256": "<sha256 of recovery/recovered_patch.txt bytes>"
     },
     "ledger": {
       "transaction_count": 0,
       "account_count": 0,
       "chain_root_sha256": "<sha256>",
       "total_volume_cents": 0,
       "net_balance_cents": {},
       "corrupt_tx_ids": []
     },
     "archive": {
       "reconstructed_sha256": "<sha256 of intact bundle.tar.gz>",
       "extracted_files": {
         "<relative/path>": "<sha256>"
       }
     }
   }
   ```
   *(Replace placeholder values with actual recovered results. Note: `history_length` is the exact count of commits along the parent chain from `target_commit_sha` back to `root_commit_sha`, inclusive.)*

## Constraints

- Preserve all original files under `manifests/`, `archives/`, `db/`, and `repo.git/objects/`.
- Pure Python >=3.11 standard library and `git` CLI only.
- Do not modify `tests/test_smoke.py`.

## Verification

Run the smoke test suite:

```bash
pytest tests/test_smoke.py
```

Your recovery outputs will be evaluated by a hidden verification suite checking exact cryptographic hashes, row-by-row ledger integrity, commit ancestry, patch diff accuracy, archive extraction, and evidence non-tampering.
