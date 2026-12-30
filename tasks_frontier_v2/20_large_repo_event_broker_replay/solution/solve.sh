#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
from pathlib import Path

root = Path(".")

# 1. Fix broker/index.py: greatest offset <= target_offset
idx_path = root / "broker/index.py"
idx_src = idx_path.read_text()
old_idx = """        lo = 0
        hi = len(self._entries) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self._entries[mid].relative_offset < rel:
                lo = mid + 1
            else:
                hi = mid
        return self._entries[lo]"""
new_idx = """        lo = 0
        hi = len(self._entries) - 1
        ans = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if self._entries[mid].relative_offset <= rel:
                ans = mid
                lo = mid + 1
            else:
                hi = mid - 1
        return self._entries[ans]"""
assert old_idx in idx_src, "index.py patch anchor not found"
idx_path.write_text(idx_src.replace(old_idx, new_idx, 1))

# 2. Fix broker/recovery.py: truncate to exact bad/truncated frame start pos
rec_path = root / "broker/recovery.py"
rec_src = rec_path.read_text()
old_rec = """    pos = 0
    prev_frame_pos = 0
    valid_records = 0

    while pos < original_size:
        payload, next_pos, status = read_frame_at(data, pos)
        if status == "eof":
            break
        if status == "truncated":
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=valid_records,
                original_bytes=original_size,
                truncated_to_bytes=original_size,
                status="repaired_truncated",
            )
        if status in ("bad_crc", "bad_magic"):
            truncate_at = prev_frame_pos if valid_records > 0 else 0
            with segment.log_path.open("r+b") as fh:
                fh.truncate(truncate_at)
                fh.flush()
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=max(0, valid_records - 1) if valid_records > 0 else 0,
                original_bytes=original_size,
                truncated_to_bytes=truncate_at,
                status=f"repaired_{status.removeprefix('bad_')}",
            )
        assert payload is not None
        try:
            Record.decode(payload)
        except Exception:
            truncate_at = prev_frame_pos if valid_records > 0 else 0
            with segment.log_path.open("r+b") as fh:
                fh.truncate(truncate_at)
                fh.flush()
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=max(0, valid_records - 1) if valid_records > 0 else 0,
                original_bytes=original_size,
                truncated_to_bytes=truncate_at,
                status="repaired_crc",
            )
        prev_frame_pos = pos
        valid_records += 1
        pos = next_pos"""
new_rec = """    pos = 0
    valid_records = 0

    while pos < original_size:
        payload, next_pos, status = read_frame_at(data, pos)
        if status == "eof":
            break
        if status in ("truncated", "bad_crc", "bad_magic"):
            with segment.log_path.open("r+b") as fh:
                fh.truncate(pos)
                fh.flush()
            segment.rebuild_index()
            rep_status = (
                "repaired_truncated"
                if status == "truncated"
                else f"repaired_{status.removeprefix('bad_')}"
            )
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=valid_records,
                original_bytes=original_size,
                truncated_to_bytes=pos,
                status=rep_status,
            )
        assert payload is not None
        try:
            Record.decode(payload)
        except Exception:
            with segment.log_path.open("r+b") as fh:
                fh.truncate(pos)
                fh.flush()
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=valid_records,
                original_bytes=original_size,
                truncated_to_bytes=pos,
                status="repaired_crc",
            )
        valid_records += 1
        pos = next_pos"""
assert old_rec in rec_src, "recovery.py patch anchor not found"
rec_path.write_text(rec_src.replace(old_rec, new_rec, 1))

# 3. Fix broker/compaction.py: retain tombstones within delete_retention_ms or when older live key exists
cmp_path = root / "broker/compaction.py"
cmp_src = cmp_path.read_text()
old_cmp_1 = """                if rec.is_tombstone:
                    tombstones_dropped += 1
                    continue"""
new_cmp_1 = """                if rec.is_tombstone:
                    if (now_ms - rec.timestamp_ms) < self.delete_retention_ms:
                        tombstones_retained += 1
                        kept.append(rec)
                    else:
                        tombstones_dropped += 1
                    continue"""
assert old_cmp_1 in cmp_src, "compaction.py patch anchor 1 not found"
cmp_src = cmp_src.replace(old_cmp_1, new_cmp_1, 1)

old_cmp_2 = """        recs = segment.read_all()
        latest_offset_for_key: dict[bytes, int] = {}
        for rec in recs:
            latest_offset_for_key[rec.key] = rec.offset

        kept: list[Record] = []
        tombstones_retained = 0
        tombstones_dropped = 0
        for rec in recs:
            if latest_offset_for_key[rec.key] != rec.offset:
                continue
            if rec.is_tombstone:
                tombstones_dropped += 1
                continue
            kept.append(rec)"""
new_cmp_2 = """        older_live_keys: set[bytes] = set()
        for older in log.segments[:idx]:
            for orec in older.read_all():
                if not orec.is_tombstone:
                    older_live_keys.add(orec.key)

        recs = segment.read_all()
        latest_offset_for_key: dict[bytes, int] = {}
        for rec in recs:
            latest_offset_for_key[rec.key] = rec.offset

        kept: list[Record] = []
        tombstones_retained = 0
        tombstones_dropped = 0
        for rec in recs:
            if latest_offset_for_key[rec.key] != rec.offset:
                continue
            if rec.is_tombstone:
                if (now_ms - rec.timestamp_ms) < self.delete_retention_ms or rec.key in older_live_keys:
                    tombstones_retained += 1
                    kept.append(rec)
                else:
                    tombstones_dropped += 1
                continue
            kept.append(rec)"""
assert old_cmp_2 in cmp_src, "compaction.py patch anchor 2 not found"
cmp_path.write_text(cmp_src.replace(old_cmp_2, new_cmp_2, 1))

# 4. Fix broker/rebalance.py: bump generation on any move + strict gen and owner fencing
reb_path = root / "broker/rebalance.py"
reb_src = reb_path.read_text()
old_reb = """        if moved > 1 or not old_assign:
            group.generation_id += 1
        group.assignments = new_assign
        return RebalancePlan(
            generation_id=group.generation_id,
            revoked=revoked_map,
            assigned=assigned_map,
            assignments=dict(new_assign),
        )

    def validate_commit_fence(
        self,
        group_id: str,
        member_id: str,
        generation_id: int,
        tp: TopicPartition,
    ) -> None:
        \"\"\"Verify that ``member_id`` at ``generation_id`` may commit ``tp``.\"\"\"
        group = self.get_group(group_id)
        if generation_id < group.generation_id - 1:
            raise StaleGenerationError(
                f"group {group_id}: stale generation {generation_id} < current {group.generation_id}"
            )
        if tp not in group.assignments:
            raise StaleGenerationError(
                f"group {group_id}: partition {tp} is not currently assigned"
            )"""
new_reb = """        if moved > 0 or not old_assign:
            group.generation_id += 1
        group.assignments = new_assign
        return RebalancePlan(
            generation_id=group.generation_id,
            revoked=revoked_map,
            assigned=assigned_map,
            assignments=dict(new_assign),
        )

    def validate_commit_fence(
        self,
        group_id: str,
        member_id: str,
        generation_id: int,
        tp: TopicPartition,
    ) -> None:
        \"\"\"Verify that ``member_id`` at ``generation_id`` may commit ``tp``.\"\"\"
        group = self.get_group(group_id)
        if generation_id != group.generation_id:
            raise StaleGenerationError(
                f"group {group_id}: stale generation {generation_id} != current {group.generation_id}"
            )
        if tp not in group.assignments:
            raise StaleGenerationError(
                f"group {group_id}: partition {tp} is not currently assigned"
            )
        if group.assignments[tp] != member_id:
            raise StaleGenerationError(
                f"group {group_id}: member {member_id} does not own {tp} "
                f"(owner={group.assignments[tp]})"
            )"""
assert old_reb in reb_src, "rebalance.py patch anchor not found"
reb_path.write_text(reb_src.replace(old_reb, new_reb, 1))

# 5. Fix broker/outbox.py: strict per-key seq_num ordering + stable deterministic producer sequence
out_path = root / "broker/outbox.py"
out_src = out_path.read_text()
old_out_hdr = """from dataclasses import dataclass
from typing import Callable"""
new_out_hdr = """import hashlib
from dataclasses import dataclass
from typing import Callable"""
assert old_out_hdr in out_src, "outbox.py header anchor not found"
out_src = out_src.replace(old_out_hdr, new_out_hdr, 1)

old_out_body = """        due = [
            e
            for e in self._entries.values()
            if e.status in ("pending", "retry_wait") and e.next_retry_ms <= now_ms
        ]
        due.sort(key=lambda e: (e.next_retry_ms, e.entry_id))

        published: list[str] = []
        retried: list[str] = []
        dead_lettered: list[str] = []

        for entry in due:
            entry.attempts += 1
            self._attempt_seq_counter += 1
            try:
                if before_publish_hook is not None:
                    before_publish_hook(entry)
                self._producer.send(
                    entry.topic,
                    entry.partition_key,
                    entry.payload,
                    timestamp_ms=now_ms,
                    sequence=self._attempt_seq_counter,
                    headers={"outbox_entry_id": entry.entry_id.encode("utf-8")},
                )"""
new_out_body = """        by_key: dict[bytes, list[OutboxEntry]] = {}
        for e in self._entries.values():
            if e.status in ("pending", "retry_wait"):
                by_key.setdefault(e.partition_key, []).append(e)
        for entries in by_key.values():
            entries.sort(key=lambda e: (e.seq_num, e.entry_id))

        candidates: list[OutboxEntry] = []
        for key in sorted(by_key):
            for e in by_key[key]:
                candidates.append(e)

        published: list[str] = []
        retried: list[str] = []
        dead_lettered: list[str] = []
        blocked_keys: set[bytes] = set()

        for entry in candidates:
            if entry.partition_key in blocked_keys:
                continue
            if entry.next_retry_ms > now_ms:
                blocked_keys.add(entry.partition_key)
                continue
            entry.attempts += 1
            digest = hashlib.blake2b(
                f"{entry.entry_id}:{entry.seq_num}".encode("utf-8"), digest_size=4
            ).digest()
            stable_seq = 1 + (int.from_bytes(digest, "big") & 0x7FFFFFFE)
            try:
                if before_publish_hook is not None:
                    before_publish_hook(entry)
                self._producer.send(
                    entry.topic,
                    entry.partition_key,
                    entry.payload,
                    timestamp_ms=now_ms,
                    sequence=stable_seq,
                    headers={"outbox_entry_id": entry.entry_id.encode("utf-8")},
                )"""
assert old_out_body in out_src, "outbox.py body anchor not found"
out_src = out_src.replace(old_out_body, new_out_body, 1)

old_out_retry = """                else:
                    entry.status = "retry_wait"
                    entry.next_retry_ms = now_ms + self.retry_backoff_ms
                    retried.append(entry.entry_id)"""
new_out_retry = """                else:
                    entry.status = "retry_wait"
                    entry.next_retry_ms = now_ms + self.retry_backoff_ms
                    retried.append(entry.entry_id)
                    blocked_keys.add(entry.partition_key)"""
assert old_out_retry in out_src, "outbox.py retry anchor not found"
out_path.write_text(out_src.replace(old_out_retry, new_out_retry, 1))

print("All 5 broker fixes applied cleanly.")
PY
