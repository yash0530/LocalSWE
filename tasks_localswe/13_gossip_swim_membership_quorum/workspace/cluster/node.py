from __future__ import annotations

import hashlib
from typing import Any

from .merkle import MerkleTree, bucket_for_key
from .network import Network
from .storage import HintStore, KVStorage
from .swim import SwimMembership
from .types import (
    ClientResult,
    MemberState,
    Message,
    QuorumConfig,
    ValueRecord,
    Version,
)


def _ring_hash(token: str) -> int:
    return int.from_bytes(hashlib.sha256(token.encode("utf-8")).digest()[:8], "big")


class ClusterNode:
    """Dynamo-style KV node with SWIM membership, quorum R/W, hinted handoff, and Merkle sync."""

    def __init__(
        self,
        node_id: str,
        all_nodes: list[str],
        quorum: QuorumConfig,
        network: Network,
        *,
        vnodes: int = 16,
        num_buckets: int = 16,
        seed: int = 0,
        hint_retry_interval: int = 2,
        merkle_sync_interval: int = 6,
    ) -> None:
        quorum.validate()
        self.node_id = node_id
        self.all_nodes = sorted(set(all_nodes))
        self.quorum = quorum
        self.network = network
        self.vnodes = vnodes
        self.num_buckets = num_buckets
        self.hint_retry_interval = hint_retry_interval
        self.merkle_sync_interval = merkle_sync_interval

        self.storage = KVStorage()
        self.hint_store = HintStore()
        self.swim = SwimMembership(node_id=node_id, all_nodes=self.all_nodes, seed=seed)

        self._ring: list[tuple[int, str]] = []
        for nid in self.all_nodes:
            for v in range(self.vnodes):
                self._ring.append((_ring_hash(f"{nid}:{v}"), nid))
        self._ring.sort()

        self._clock = 0
        self._req_seq = 0
        self._last_hint_tick = 0
        self._last_merkle_tick = 0
        self._pending_puts: dict[int, dict[str, Any]] = {}
        self._pending_gets: dict[int, dict[str, Any]] = {}
        self.last_results: dict[int, ClientResult] = {}

        self.network.register(self)

    def _send(self, msg: Message) -> None:
        self.network.send(msg)

    def _next_version(self) -> Version:
        self._clock += 1
        return Version(timestamp=self._clock, writer_id=self.node_id)

    def _observe_timestamp(self, ts: int) -> None:
        if ts > self._clock:
            self._clock = ts

    def preference_list(self, key: str, n: int | None = None) -> list[str]:
        target_n = self.quorum.n if n is None else n
        target_n = min(target_n, len(self.all_nodes))
        h = _ring_hash(key)
        # Find starting position via linear scan (ring is small)
        start = 0
        for i, (pos, _) in enumerate(self._ring):
            if pos >= h:
                start = i
                break
        alive = set(self.swim.alive_nodes())
        chosen: list[str] = []
        for offset in range(len(self._ring)):
            nid = self._ring[(start + offset) % len(self._ring)][1]
            if nid in alive and nid not in chosen:
                chosen.append(nid)
                if len(chosen) >= target_n:
                    break
        return chosen

    def _standin_nodes(self, pref: list[str], count: int) -> list[str]:
        pref_set = set(pref)
        candidates = [
            nid for nid in self.all_nodes if nid not in pref_set and nid != self.node_id
        ]
        # Prefer nodes believed ALIVE first
        candidates.sort(key=lambda nid: (self.swim.state_of(nid) != MemberState.ALIVE, nid))
        return candidates[:count]

    def start_put(self, key: str, value: str | None, *, allow_sloppy: bool = False) -> int:
        self._req_seq += 1
        req_id = self._req_seq
        version = self._next_version()
        record = ValueRecord(value=value, version=version)
        pref = self.preference_list(key, self.quorum.n)
        self._pending_puts[req_id] = {
            "key": key,
            "record": record,
            "pref": set(pref),
            "allow_sloppy": allow_sloppy,
            "primary_acks": set(),
            "hint_acks": set(),
            "done": False,
        }
        standins = self._standin_nodes(pref, len(pref))
        standin_idx = 0
        for replica in pref:
            if replica == self.node_id or self.swim.state_of(replica) == MemberState.ALIVE:
                self._send(
                    Message(
                        src=self.node_id,
                        dst=replica,
                        kind="REPL_PUT",
                        payload={"req_id": req_id, "key": key, "record": record.to_dict()},
                    )
                )
            else:
                # Forward a durable hint to a healthy stand-in (or self if none available)
                if standin_idx < len(standins):
                    helper = standins[standin_idx]
                    standin_idx += 1
                else:
                    helper = self.node_id
                self._send(
                    Message(
                        src=self.node_id,
                        dst=helper,
                        kind="STORE_HINT",
                        payload={
                            "req_id": req_id,
                            "target_id": replica,
                            "key": key,
                            "record": record.to_dict(),
                        },
                    )
                )
        return req_id

    def client_put(
        self,
        key: str,
        value: str | None,
        *,
        allow_sloppy: bool = False,
        max_ticks: int = 20,
    ) -> ClientResult:
        req_id = self.start_put(key, value, allow_sloppy=allow_sloppy)
        for _ in range(max_ticks):
            self.network.step(tick_nodes=False)
            state = self._pending_puts[req_id]
            acks = len(state["primary_acks"])
            hint_acks = len(state["hint_acks"])
            total = acks + hint_acks if allow_sloppy else acks
            if total >= self.quorum.w - 1:
                res = ClientResult(
                    ok=True,
                    key=key,
                    value=value,
                    version=state["record"].version,
                    acks=acks,
                    hint_acks=hint_acks,
                )
                state["done"] = True
                self.last_results[req_id] = res
                return res
        state = self._pending_puts[req_id]
        res = ClientResult(
            ok=False,
            key=key,
            value=value,
            version=state["record"].version,
            acks=len(state["primary_acks"]),
            hint_acks=len(state["hint_acks"]),
            error="write quorum not reached",
        )
        state["done"] = True
        self.last_results[req_id] = res
        return res

    def start_get(self, key: str) -> int:
        self._req_seq += 1
        req_id = self._req_seq
        pref = self.preference_list(key, self.quorum.n)
        self._pending_gets[req_id] = {
            "key": key,
            "pref": set(pref),
            "responses": {},  # node_id -> ValueRecord | None
            "done": False,
        }
        for replica in pref:
            self._send(
                Message(
                    src=self.node_id,
                    dst=replica,
                    kind="REPL_GET",
                    payload={"req_id": req_id, "key": key},
                )
            )
        return req_id

    def _perform_read_repair(
        self,
        key: str,
        responses: dict[str, ValueRecord | None],
        winner: ValueRecord,
    ) -> None:
        for replica, rec in responses.items():
            if rec is None:
                continue
            if winner.version.is_newer_than(rec.version):
                self._send(
                    Message(
                        src=self.node_id,
                        dst=replica,
                        kind="REPL_PUT",
                        payload={"req_id": -1, "key": key, "record": winner.to_dict()},
                    )
                )

    def client_get(self, key: str, *, max_ticks: int = 20) -> ClientResult:
        req_id = self.start_get(key)
        for _ in range(max_ticks):
            self.network.step(tick_nodes=False)
            state = self._pending_gets[req_id]
            if len(state["responses"]) >= self.quorum.r - 1:
                break
        state = self._pending_gets[req_id]
        state["done"] = True
        if len(state["responses"]) < self.quorum.r - 1:
            res = ClientResult(
                ok=False,
                key=key,
                acks=len(state["responses"]),
                error="read quorum not reached",
            )
            self.last_results[req_id] = res
            return res

        winner: ValueRecord | None = None
        for rec in state["responses"].values():
            if rec is not None:
                if winner is None or rec.version.is_newer_than(winner.version):
                    winner = rec
        if winner is not None:
            self._perform_read_repair(key, state["responses"], winner)
            res = ClientResult(
                ok=True,
                key=key,
                value=winner.value,
                version=winner.version,
                acks=len(state["responses"]),
            )
        else:
            res = ClientResult(
                ok=True,
                key=key,
                value=None,
                version=None,
                acks=len(state["responses"]),
            )
        self.last_results[req_id] = res
        return res

    def replay_hints(self, tick: int) -> int:
        sent = 0
        for hint in self.hint_store.all_hints():
            if hint.target_id == self.node_id:
                self.storage.apply(hint.key, hint.record)
                self.hint_store.remove_hint(hint.target_id, hint.key, hint.record.version)
                continue
            if self.swim.state_of(hint.target_id) == MemberState.ALIVE:
                self._send(
                    Message(
                        src=self.node_id,
                        dst=hint.target_id,
                        kind="HINT_DELIVER",
                        payload={"key": hint.key, "record": hint.record.to_dict()},
                    )
                )
                self.hint_store.remove_hint(hint.target_id, hint.key, hint.record.version)
                sent += 1
        return sent

    def merkle_tree(self) -> MerkleTree:
        return MerkleTree.from_snapshot(self.storage.snapshot(), num_buckets=self.num_buckets)

    def start_merkle_sync(self, peer_id: str) -> None:
        tree = self.merkle_tree()
        self._send(
            Message(
                src=self.node_id,
                dst=peer_id,
                kind="MERKLE_REQ",
                payload={"hashes": tree.to_wire_dict()},
            )
        )

    def reincarnate(self, tick: int) -> None:
        self.swim.reincarnate(tick)

    def on_tick(self, tick: int) -> None:
        self.swim.on_tick(tick, self._send)
        if tick - self._last_hint_tick >= self.hint_retry_interval:
            self._last_hint_tick = tick
            self.replay_hints(tick)
        if tick - self._last_merkle_tick >= self.merkle_sync_interval:
            self._last_merkle_tick = tick
            peers = [nid for nid in self.all_nodes if nid != self.node_id]
            if peers:
                peer = peers[(tick // self.merkle_sync_interval) % len(peers)]
                self.start_merkle_sync(peer)

    def on_message(self, msg: Message) -> None:
        tick = self.network.tick
        if self.swim.handle_message(msg, tick, self._send):
            return

        kind = msg.kind
        p = msg.payload

        if kind == "REPL_PUT":
            key = str(p["key"])
            record = ValueRecord.from_dict(p["record"])
            self._observe_timestamp(record.version.timestamp)
            self.storage.apply(key, record)
            req_id = int(p.get("req_id", -1))
            if req_id >= 0:
                self._send(
                    Message(
                        src=self.node_id,
                        dst=msg.src,
                        kind="REPL_PUT_ACK",
                        payload={"req_id": req_id, "key": key, "version": record.version.to_dict()},
                    )
                )
            return

        if kind == "REPL_PUT_ACK":
            req_id = int(p["req_id"])
            state = self._pending_puts.get(req_id)
            if state is not None and not state["done"] and msg.src in state["pref"]:
                state["primary_acks"].add(msg.src)
            return

        if kind == "STORE_HINT":
            target_id = str(p["target_id"])
            key = str(p["key"])
            record = ValueRecord.from_dict(p["record"])
            self._observe_timestamp(record.version.timestamp)
            self.hint_store.add_hint(target_id, key, record, tick)
            req_id = int(p.get("req_id", -1))
            if req_id >= 0:
                self._send(
                    Message(
                        src=self.node_id,
                        dst=msg.src,
                        kind="STORE_HINT_ACK",
                        payload={"req_id": req_id, "target_id": target_id, "key": key},
                    )
                )
            return

        if kind == "STORE_HINT_ACK":
            req_id = int(p["req_id"])
            state = self._pending_puts.get(req_id)
            if state is not None and not state["done"]:
                state["hint_acks"].add(msg.src)
            return

        if kind == "HINT_DELIVER":
            key = str(p["key"])
            record = ValueRecord.from_dict(p["record"])
            self._observe_timestamp(record.version.timestamp)
            self.storage.apply(key, record)
            self._send(
                Message(
                    src=self.node_id,
                    dst=msg.src,
                    kind="HINT_ACK",
                    payload={"key": key, "version": record.version.to_dict()},
                )
            )
            return

        if kind == "HINT_ACK":
            key = str(p["key"])
            version = Version.from_dict(p["version"])
            self.hint_store.remove_hint(msg.src, key, version)
            return

        if kind == "REPL_GET":
            key = str(p["key"])
            req_id = int(p["req_id"])
            rec = self.storage.get(key)
            self._send(
                Message(
                    src=self.node_id,
                    dst=msg.src,
                    kind="REPL_GET_RESP",
                    payload={
                        "req_id": req_id,
                        "key": key,
                        "record": rec.to_dict() if rec is not None else None,
                    },
                )
            )
            return

        if kind == "REPL_GET_RESP":
            req_id = int(p["req_id"])
            state = self._pending_gets.get(req_id)
            if state is not None and not state["done"] and msg.src in state["pref"]:
                raw = p["record"]
                rec = ValueRecord.from_dict(raw) if raw is not None else None
                if rec is not None:
                    self._observe_timestamp(rec.version.timestamp)
                state["responses"][msg.src] = rec
            return

        if kind == "MERKLE_REQ":
            remote_hashes = MerkleTree.from_wire_dict(p["hashes"])
            local_tree = self.merkle_tree()
            diff_buckets = local_tree.diff_buckets(remote_hashes)
            entries: list[dict[str, Any]] = []
            for b in diff_buckets:
                for key in local_tree.bucket_keys(b):
                    rec = self.storage.get(key)
                    if rec is not None:
                        entries.append({"key": key, "record": rec.to_dict()})
            self._send(
                Message(
                    src=self.node_id,
                    dst=msg.src,
                    kind="MERKLE_RESP",
                    payload={"buckets": diff_buckets, "entries": entries},
                )
            )
            return

        if kind == "MERKLE_RESP":
            for item in p.get("entries", []):
                key = str(item["key"])
                rec = ValueRecord.from_dict(item["record"])
                self._observe_timestamp(rec.version.timestamp)
                self.storage.apply(key, rec)
            buckets = set(int(b) for b in p.get("buckets", []))
            if buckets:
                push_entries: list[dict[str, Any]] = []
                for key, rec in self.storage.items():
                    if bucket_for_key(key, self.num_buckets) in buckets:
                        push_entries.append({"key": key, "record": rec.to_dict()})
                if push_entries:
                    self._send(
                        Message(
                            src=self.node_id,
                            dst=msg.src,
                            kind="MERKLE_PUSH",
                            payload={"entries": push_entries},
                        )
                    )
            return

        if kind == "MERKLE_PUSH":
            for item in p.get("entries", []):
                key = str(item["key"])
                rec = ValueRecord.from_dict(item["record"])
                self._observe_timestamp(rec.version.timestamp)
                self.storage.apply(key, rec)
            return
