from __future__ import annotations

import hashlib
import json

from .types import ValueRecord


def bucket_for_key(key: str, num_buckets: int = 16) -> int:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % num_buckets


def _sha256_hex(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _leaf_digest(entries: list[tuple[str, ValueRecord]]) -> str:
    canonical = [
        {
            "key": k,
            "value": rec.value,
        }
        for k, rec in sorted(entries, key=lambda item: item[0])
    ]
    return _sha256_hex(json.dumps(canonical, sort_keys=True, separators=(",", ":")))


class MerkleTree:
    """Fixed-depth binary Merkle tree over a snapshot of KV records."""

    def __init__(self, snapshot: dict[str, ValueRecord], num_buckets: int = 16) -> None:
        if num_buckets < 1 or (num_buckets & (num_buckets - 1)) != 0:
            raise ValueError(f"num_buckets must be a power of two, got {num_buckets}")
        self.num_buckets = num_buckets
        self.depth = num_buckets.bit_length() - 1
        self._buckets: list[list[tuple[str, ValueRecord]]] = [[] for _ in range(num_buckets)]
        for key, rec in snapshot.items():
            idx = bucket_for_key(key, num_buckets)
            self._buckets[idx].append((key, rec))

        # nodes[(level, index)] -> hex digest; level 0 is root, level == depth are leaves
        self._nodes: dict[tuple[int, int], str] = {}
        for idx in range(num_buckets):
            self._nodes[(self.depth, idx)] = _leaf_digest(self._buckets[idx])
        for level in range(self.depth - 1, -1, -1):
            count = 1 << level
            for idx in range(count):
                left = self._nodes[(level + 1, idx * 2)]
                right = self._nodes[(level + 1, idx * 2 + 1)]
                self._nodes[(level, idx)] = _sha256_hex(f"{left}:{right}")

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, ValueRecord], num_buckets: int = 16) -> "MerkleTree":
        return cls(snapshot, num_buckets=num_buckets)

    @property
    def root_hash(self) -> str:
        return self._nodes[(0, 0)]

    def bucket_keys(self, bucket: int) -> list[str]:
        return sorted(k for k, _ in self._buckets[bucket])

    def node_hash(self, level: int, index: int) -> str:
        return self._nodes[(level, index)]

    def tree_hashes(self) -> dict[tuple[int, int], str]:
        return dict(self._nodes)

    def to_wire_dict(self) -> dict[str, str]:
        return {f"{lvl}:{idx}": h for (lvl, idx), h in self._nodes.items()}

    @staticmethod
    def from_wire_dict(data: dict[str, str]) -> dict[tuple[int, int], str]:
        out: dict[tuple[int, int], str] = {}
        for k, v in data.items():
            lvl_s, idx_s = k.split(":", 1)
            out[(int(lvl_s), int(idx_s))] = v
        return out

    def diff_buckets(self, remote_hashes: dict[tuple[int, int], str]) -> list[int]:
        if remote_hashes.get((0, 0)) == self._nodes[(0, 0)]:
            return []
        differing: list[int] = []

        def walk(level: int, idx: int) -> None:
            if remote_hashes.get((level, idx)) == self._nodes[(level, idx)]:
                return
            if level == self.depth:
                differing.append(idx)
                return
            walk(level + 1, idx * 2)
            walk(level + 1, idx * 2 + 2)

        walk(0, 0)
        return sorted(set(differing))


def compute_sync_diff(local_tree: MerkleTree, remote_tree: MerkleTree) -> list[int]:
    if local_tree.num_buckets != remote_tree.num_buckets:
        raise ValueError("Merkle trees must have the same num_buckets")
    return local_tree.diff_buckets(remote_tree.tree_hashes())
