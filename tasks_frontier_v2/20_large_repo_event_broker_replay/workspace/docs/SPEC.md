# Partitioned Log-Compacted Event Broker Normative Specification

This document specifies exact storage, recovery, compaction, indexing, rebalancing, and transactional outbox semantics for the `broker` package.

## 1. On-Disk Framing & CRC32 Crash Recovery
- Each segment `.log` file consists of concatenated frames: `[4B magic b"BRK1"][4B crc32][4B payload_len][payload]`.
- On crash recovery (`recover_segment` / `recover_partition_log`):
  - Scan frames sequentially from byte `0`.
  - Every frame with valid magic, complete `payload_len`, matching CRC32, and decodable `Record` payload MUST be preserved.
  - On the **first** truncated (`"truncated"`), bad-magic (`"bad_magic"`), bad-CRC (`"bad_crc"`), or undecodable frame starting at byte offset `pos`:
    - Truncate the `.log` file to **exact byte offset `pos`** (preserving ALL preceding valid frames and removing the incomplete/corrupt frame plus all trailing bytes).
    - Rebuild the sparse offset index `.idx` to match the surviving valid records.
    - Return `RecoveryReport` with `valid_records` equal to the exact count of preserved records, `truncated_to_bytes == pos`, and `status` in `("repaired_truncated", "repaired_magic", "repaired_crc")` (`"clean"` if no repair was needed).
  - Clean appends after recovery MUST succeed and read back seamlessly without `CorruptRecordError`.

## 2. Sparse Offset Index Lookup
- A segment's sparse offset index stores strictly increasing `(relative_offset, position)` entries.
- `SparseOffsetIndex.lookup(target_offset)` computes `rel = target_offset - base_offset` and MUST return the entry with the **greatest `relative_offset <= rel`**.
  - If the index is empty or `rel < entries[0].relative_offset`, return `None` (caller begins scanning from byte 0).
  - If `rel >= entries[-1].relative_offset`, return `entries[-1]`.
  - For any exact match `entries[i].relative_offset == rel`, return `entries[i]`.
  - For any offset strictly between `entries[i].relative_offset` and `entries[i + 1].relative_offset`, return `entries[i]`.

## 3. Log Compaction and Tombstone Retention
- A record with `value is None` (`is_tombstone == True`) is a deletion tombstone for `record.key`.
- When compacting sealed segments at wall clock `now_ms`:
  - Original record offsets are preserved strictly and sparse indexes are rebuilt.
  - Only the highest-offset record per key across the compacted segments is considered.
  - If a key's latest record in a compacted segment is a **tombstone**:
    - It MUST be **retained** if `(now_ms - rec.timestamp_ms) < delete_retention_ms`.
    - Even if `(now_ms - rec.timestamp_ms) >= delete_retention_ms`, it MUST still be **retained** if any **older uncompacted segment** still contains a live (non-tombstone) record for that key (e.g., during single-segment compaction of segment `k` when segment `< k` holds a live value for the same key).
    - Only when `(now_ms - rec.timestamp_ms) >= delete_retention_ms` AND no older segment holds a live value for that key may the tombstone be dropped.
- Compaction MUST never resurrect a deleted key when reading `log.latest_state()` before or after restart.

## 4. Consumer Group Cooperative Rebalance & Generation Fencing
- Every rebalance that changes membership or moves **at least one** partition (`moved > 0`) MUST increment `group.generation_id` monotonically by 1.
- Commit fencing (`validate_commit_fence(group_id, member_id, generation_id, tp)`):
  - Reject with `StaleGenerationError` if `generation_id != group.generation_id` (no grace window for stale generations such as `generation_id == current - 1`).
  - Reject with `StaleGenerationError` if `tp` is not currently assigned or `group.assignments.get(tp) != member_id`.
- After a rebalance, newly assigned owners resume strictly from the last validly committed offset (default `0`).

## 5. Transactional Outbox Ordering & Idempotent Retry
- Outbox entries carry `(entry_id, topic, partition_key, payload, seq_num, status, attempts, next_retry_ms)`.
- **Strict per-key ordering**: For each `partition_key`, entries with `status in ("pending", "retry_wait")` MUST be attempted in ascending `(seq_num, entry_id)` order. If an earlier entry for `partition_key` is still in `"retry_wait"` (either not yet due or failed during the current drain), **no higher-`seq_num` entry for the same `partition_key` may be published** until that earlier entry either succeeds (`"published"`) or is routed to the DLQ (`"dead_letter"`). Other partition keys MUST NOT be blocked.
- **Idempotent publish on retry**: When publishing an outbox entry via `IdempotentProducer.send(...)`, the processor MUST pass a **stable, deterministic `sequence`** derived from the entry (e.g., `entry.seq_num`) rather than allocating a fresh sequence per attempt. Thus, if a broker publish succeeds but a subsequent local step fails (`after_publish_hook` raises), retrying the entry deduplicates cleanly instead of double-publishing into the partition log.
- When `entry.attempts >= max_retries`, the entry transitions to `"dead_letter"`, is pushed to `DeadLetterQueue` preserving `(entry_id, topic, partition_key, seq_num, payload, attempts, error)`, and unblocks later entries for the same `partition_key`.
