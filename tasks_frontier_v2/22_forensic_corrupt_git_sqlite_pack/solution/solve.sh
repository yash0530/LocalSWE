#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PYEOF'
import hashlib
import io
import json
import sqlite3
import subprocess
import tarfile
from pathlib import Path

ws = Path.cwd()
rec = ws / "recovery"
ext = rec / "extracted"
rec.mkdir(parents=True, exist_ok=True)
ext.mkdir(parents=True, exist_ok=True)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ---------------------------------------------------------------------------
# 1. Git forensics via fsck on repo.git
# ---------------------------------------------------------------------------
git_dir = ws / "repo.git"
fsck_proc = subprocess.run(
    ["git", f"--git-dir={git_dir}", "fsck", "--unreachable", "--dangling", "--full"],
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
    text=True,
    check=False,
)
fsck_out = fsck_proc.stdout
commit_shas = []
for line in fsck_out.splitlines():
    parts = line.split()
    if len(parts) == 3 and parts[1] == "commit":
        commit_shas.append(parts[2])

target_sha = None
decoy_sha = None
for sha in sorted(set(commit_shas)):
    msg = subprocess.check_output(
        ["git", f"--git-dir={git_dir}", "show", "-s", "--format=%B", sha], text=True
    )
    if "hotfix(INC-4829)" in msg or "INC-4829" in msg:
        target_sha = sha
    elif "aborted" in msg.lower() or "wip:" in msg.lower():
        decoy_sha = sha

assert target_sha and decoy_sha, f"Failed to locate target/decoy commits: {commit_shas}"
ancestry = subprocess.check_output(
    ["git", f"--git-dir={git_dir}", "rev-list", target_sha], text=True
).splitlines()
parent_sha = ancestry[1]
root_sha = ancestry[-1]
history_length = len(ancestry)

patch_bytes = subprocess.check_output(
    ["git", f"--git-dir={git_dir}", "diff", parent_sha, target_sha]
)
patch_path = rec / "recovered_patch.txt"
patch_path.write_bytes(patch_bytes)
patch_sha256 = sha256_bytes(patch_bytes)

# ---------------------------------------------------------------------------
# 2. Ledger reconstruction across SQLite, backups, and WAL fragment
# ---------------------------------------------------------------------------
ledger_manifest = json.loads((ws / "manifests" / "ledger_manifest.json").read_text(encoding="utf-8"))
fields = ledger_manifest["row_hash_fields"]


def tx_hash(tx: dict) -> str:
    payload = {k: tx[k] for k in fields}
    return sha256_bytes(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))


candidates: list[dict] = []
conn = sqlite3.connect(f"file:{ws / 'db' / 'ledger.sqlite'}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
accounts = [
    dict(row)
    for row in conn.execute("SELECT account_id, owner, currency, initial_balance_cents FROM accounts ORDER BY account_id")
]
for row in conn.execute("SELECT * FROM transactions ORDER BY seq"):
    candidates.append(dict(row))
conn.close()

for jpath in (
    ws / "db" / "backups" / "part_a.jsonl",
    ws / "db" / "backups" / "part_b.jsonl",
    ws / "db" / "ledger_wal_fragment.jsonl",
):
    for line in jpath.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            candidates.append(json.loads(line))

valid_by_seq: dict[int, dict] = {}
corrupt_tx_ids: set[str] = set()
for rec_row in candidates:
    if tx_hash(rec_row) == rec_row.get("row_sha256"):
        valid_by_seq[rec_row["seq"]] = rec_row
    else:
        corrupt_tx_ids.add(rec_row["tx_id"])

# Verify prev_hash chain strictly from genesis
prev = ledger_manifest["genesis_hash"]
verified_txs = []
for seq in sorted(valid_by_seq):
    t = valid_by_seq[seq]
    assert t["prev_hash"] == prev, f"Chain mismatch at seq {seq}"
    verified_txs.append(t)
    prev = t["row_sha256"]

assert prev == ledger_manifest["expected_chain_root_sha256"]
total_volume = sum(t["amount_cents"] for t in verified_txs)
net_balance = {a["account_id"]: a["initial_balance_cents"] for a in accounts}
for t in verified_txs:
    net_balance[t["from_account"]] -= t["amount_cents"]
    net_balance[t["to_account"]] += t["amount_cents"]
net_balance = dict(sorted(net_balance.items()))

recovered_ledger = {
    "accounts": accounts,
    "transactions": verified_txs,
    "chain_root_sha256": prev,
    "total_volume_cents": total_volume,
    "net_balance_cents": net_balance,
    "corrupt_tx_ids": sorted(corrupt_tx_ids),
}
(rec / "recovered_ledger.json").write_text(json.dumps(recovered_ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")

# ---------------------------------------------------------------------------
# 3. Archive XOR parity reconstruction and extraction
# ---------------------------------------------------------------------------
arch_dir = ws / "archives"
meta = json.loads((arch_dir / "archive_meta.json").read_text(encoding="utf-8"))
shard_count = meta["shard_count"]
shard_size = meta["shard_size_bytes"]
last_len = meta["last_shard_actual_bytes"]
expected_shards = meta["expected_clean_shard_sha256"]

parity = (arch_dir / meta["parity_file"]).read_bytes()
assert sha256_bytes(parity) == expected_shards[meta["parity_file"]]

shards: list[bytes | None] = []
missing_idx = None
for i in range(shard_count):
    name = f"bundle.tar.gz.part{i:02d}"
    raw = (arch_dir / name).read_bytes()
    if i == shard_count - 1:
        raw_trimmed = raw[:last_len]
        if sha256_bytes(raw_trimmed) == expected_shards[name]:
            shards.append(raw_trimmed + b"\x00" * (shard_size - last_len))
        else:
            shards.append(None)
            missing_idx = i
    else:
        if sha256_bytes(raw) == expected_shards[name]:
            shards.append(raw)
        else:
            shards.append(None)
            missing_idx = i

if missing_idx is not None:
    rebuilt = bytearray(parity)
    for i, s in enumerate(shards):
        if i == missing_idx or s is None:
            continue
        for j, b in enumerate(s):
            rebuilt[j] ^= b
    shards[missing_idx] = bytes(rebuilt)
    name = f"bundle.tar.gz.part{missing_idx:02d}"
    check_bytes = shards[missing_idx][:last_len] if missing_idx == shard_count - 1 else shards[missing_idx]
    assert sha256_bytes(check_bytes) == expected_shards[name]

full_bytes = b"".join(
    (s[:last_len] if i == shard_count - 1 else s) for i, s in enumerate(shards)
)
archive_sha = sha256_bytes(full_bytes)

# Verify archive checksum against manifests/sha256sums.txt
sums = {}
for line in (ws / "manifests" / "sha256sums.txt").read_text(encoding="utf-8").splitlines():
    parts = line.split()
    if len(parts) == 2:
        sums[parts[1]] = parts[0]
assert archive_sha == sums["bundle.tar.gz"]

extracted_hashes: dict[str, str] = {}
with tarfile.open(fileobj=io.BytesIO(full_bytes), mode="r:gz") as tf:
    for member in tf.getmembers():
        if member.isfile():
            target = (ext / member.name).resolve()
            assert str(target).startswith(str(ext.resolve()))
            target.parent.mkdir(parents=True, exist_ok=True)
            data = tf.extractfile(member).read()
            target.write_bytes(data)
            extracted_hashes[member.name] = sha256_bytes(data)
extracted_hashes = dict(sorted(extracted_hashes.items()))

# ---------------------------------------------------------------------------
# 4. Write recovery/report.json
# ---------------------------------------------------------------------------
report = {
    "incident_id": "INC-4829",
    "git": {
        "target_commit_sha": target_sha,
        "parent_commit_sha": parent_sha,
        "root_commit_sha": root_sha,
        "history_length": history_length,
        "decoy_commit_sha": decoy_sha,
        "recovered_patch_sha256": patch_sha256,
    },
    "ledger": {
        "transaction_count": len(verified_txs),
        "account_count": len(accounts),
        "chain_root_sha256": prev,
        "total_volume_cents": total_volume,
        "net_balance_cents": net_balance,
        "corrupt_tx_ids": sorted(corrupt_tx_ids),
    },
    "archive": {
        "reconstructed_sha256": archive_sha,
        "extracted_files": extracted_hashes,
    },
}
(rec / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PYEOF
