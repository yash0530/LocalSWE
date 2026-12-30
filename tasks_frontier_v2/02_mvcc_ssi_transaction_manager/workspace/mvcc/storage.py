from __future__ import annotations

from typing import Any

from .version import Version


def key_in_range(key: str, start_key: str | None, end_key: str | None) -> bool:
    if start_key is not None and key < start_key:
        return False
    if end_key is not None and key >= end_key:
        return False
    return True


class VersionStore:
    """In-memory multi-version store maintaining per-key commit-ordered version chains."""

    def __init__(self) -> None:
        # Each list is strictly ascending by commit_ts.
        self._chains: dict[str, list[Version]] = {}

    def put_version(
        self,
        key: str,
        value: Any,
        commit_ts: int,
        txn_id: int,
        is_tombstone: bool = False,
    ) -> Version:
        ver = Version(
            key=key,
            value=value,
            commit_ts=commit_ts,
            txn_id=txn_id,
            is_tombstone=is_tombstone,
        )
        chain = self._chains.setdefault(key, [])
        chain.append(ver)
        return ver

    def get_visible(self, key: str, read_ts: int) -> Version | None:
        chain = self._chains.get(key)
        if not chain:
            return None
        for ver in reversed(chain):
            if ver.commit_ts <= read_ts:
                return ver
        return None

    def latest_version(self, key: str) -> Version | None:
        chain = self._chains.get(key)
        if not chain:
            return None
        return chain[-1]

    def has_conflict_after(self, key: str, read_ts: int) -> bool:
        """Return True if any committed version of key has commit_ts > read_ts."""
        latest = self.latest_version(key)
        return latest is not None and latest.commit_ts > read_ts

    def writers_after(self, key: str, read_ts: int) -> set[int]:
        """Return txn_ids of committed versions of key (including tombstones) with commit_ts > read_ts."""
        chain = self._chains.get(key)
        if not chain:
            return set()
        out: set[int] = set()
        for ver in reversed(chain):
            if ver.commit_ts <= read_ts:
                break
            out.add(ver.txn_id)
        return out

    def keys_in_range(self, start_key: str | None, end_key: str | None) -> list[str]:
        return sorted(k for k in self._chains if key_in_range(k, start_key, end_key))

    def scan_visible(
        self,
        start_key: str | None,
        end_key: str | None,
        read_ts: int,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key in self.keys_in_range(start_key, end_key):
            ver = self.get_visible(key, read_ts)
            if ver is not None and not ver.is_tombstone:
                result[key] = ver.value
        return result
