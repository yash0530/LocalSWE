from __future__ import annotations

import random
from typing import Any, Callable

from .types import MemberInfo, MemberState, Message

SendFn = Callable[[Message], None]


class SwimMembership:
    """SWIM failure detector with indirect probing, suspicion, gossip dissemination, and refutation."""

    def __init__(
        self,
        node_id: str,
        all_nodes: list[str],
        *,
        seed: int = 0,
        ping_interval: int = 2,
        ping_timeout: int = 5,
        indirect_timeout: int = 9,
        suspect_timeout: int = 12,
        indirect_k: int = 2,
        gossip_fanout: int = 4,
        gossip_retransmit_limit: int = 6,
    ) -> None:
        self.node_id = node_id
        self.all_nodes = sorted(set(all_nodes))
        self.rng = random.Random(seed)
        self.ping_interval = ping_interval
        self.ping_timeout = ping_timeout
        self.indirect_timeout = indirect_timeout
        self.suspect_timeout = suspect_timeout
        self.indirect_k = indirect_k
        self.gossip_fanout = gossip_fanout
        self.gossip_retransmit_limit = gossip_retransmit_limit

        self.incarnation = 0
        self.members: dict[str, MemberInfo] = {
            nid: MemberInfo(node_id=nid, state=MemberState.ALIVE, incarnation=0, last_change_tick=0)
            for nid in self.all_nodes
        }
        self._gossip_queue: dict[str, tuple[MemberInfo, int]] = {}
        self._next_ping_tick = 1
        self._probe_order: list[str] = []
        self._ping_seq = 0
        # seq -> {target, sent_tick, stage ("direct"|"indirect"), indirect_sent_tick}
        self._inflight: dict[int, dict[str, Any]] = {}
        # relay_seq -> {origin, target, origin_seq}
        self._relay_pending: dict[int, dict[str, Any]] = {}
        # target -> tick when marked SUSPECT
        self._suspect_since: dict[str, int] = {}

    def state_of(self, node_id: str) -> MemberState:
        info = self.members.get(node_id)
        return info.state if info is not None else MemberState.DEAD

    def alive_nodes(self) -> list[str]:
        return sorted(nid for nid, info in self.members.items() if info.state == MemberState.ALIVE)

    def non_dead_nodes(self) -> list[str]:
        return sorted(nid for nid, info in self.members.items() if info.state != MemberState.DEAD)

    def enqueue_gossip(self, info: MemberInfo) -> None:
        self._gossip_queue[info.node_id] = (
            MemberInfo(
                node_id=info.node_id,
                state=info.state,
                incarnation=info.incarnation,
                last_change_tick=info.last_change_tick,
            ),
            self.gossip_retransmit_limit,
        )

    def _drain_gossip(self) -> list[dict[str, Any]]:
        if not self._gossip_queue:
            return []
        selected: list[dict[str, Any]] = []
        items = sorted(self._gossip_queue.items(), key=lambda kv: (-kv[1][1], kv[0]))
        for nid, (info, rem) in items[: self.gossip_fanout]:
            selected.append(info.to_dict())
            if rem <= 1:
                del self._gossip_queue[nid]
            else:
                self._gossip_queue[nid] = (info, rem - 1)
        return selected

    def reincarnate(self, tick: int) -> MemberInfo:
        """Advance local incarnation and announce ALIVE after restart or recovery."""
        self.incarnation += 1
        info = MemberInfo(
            node_id=self.node_id,
            state=MemberState.ALIVE,
            incarnation=self.incarnation,
            last_change_tick=tick,
        )
        self.members[self.node_id] = info
        self._suspect_since.pop(self.node_id, None)
        self.enqueue_gossip(info)
        return info

    def mark_suspect(self, target_id: str, tick: int) -> bool:
        if target_id == self.node_id:
            return False
        cur = self.members.get(target_id)
        if cur is None or cur.state != MemberState.ALIVE:
            return False
        updated = MemberInfo(
            node_id=target_id,
            state=MemberState.SUSPECT,
            incarnation=cur.incarnation,
            last_change_tick=tick,
        )
        self.members[target_id] = updated
        self._suspect_since[target_id] = tick
        self.enqueue_gossip(updated)
        return True

    def mark_dead(self, target_id: str, tick: int) -> bool:
        if target_id == self.node_id:
            return False
        cur = self.members.get(target_id)
        if cur is None or cur.state == MemberState.DEAD:
            return False
        updated = MemberInfo(
            node_id=target_id,
            state=MemberState.DEAD,
            incarnation=cur.incarnation,
            last_change_tick=tick,
        )
        self.members[target_id] = updated
        self._suspect_since.pop(target_id, None)
        self.enqueue_gossip(updated)
        return True

    def apply_update(self, incoming: MemberInfo, tick: int) -> bool:
        """Merge a remote membership observation using SWIM incarnation & state precedence."""
        nid = incoming.node_id
        if nid == self.node_id:
            if incoming.state in (MemberState.SUSPECT, MemberState.DEAD):
                if incoming.incarnation >= self.incarnation:
                    self.incarnation += 1
                    alive = MemberInfo(
                        node_id=self.node_id,
                        state=MemberState.ALIVE,
                        incarnation=self.incarnation,
                        last_change_tick=tick,
                    )
                    self.members[self.node_id] = alive
                    self.enqueue_gossip(alive)
                    return True
            elif incoming.state == MemberState.ALIVE and incoming.incarnation > self.incarnation:
                self.incarnation = incoming.incarnation
                self.members[self.node_id] = MemberInfo(
                    node_id=self.node_id,
                    state=MemberState.ALIVE,
                    incarnation=self.incarnation,
                    last_change_tick=tick,
                )
            return False

        cur = self.members.get(nid)
        if cur is None:
            new_info = MemberInfo(
                node_id=nid,
                state=incoming.state,
                incarnation=incoming.incarnation,
                last_change_tick=tick,
            )
            self.members[nid] = new_info
            if incoming.state == MemberState.SUSPECT:
                self._suspect_since[nid] = tick
            self.enqueue_gossip(new_info)
            return True

        if incoming.incarnation > cur.incarnation or incoming.state > cur.state:
            updated = MemberInfo(
                node_id=nid,
                state=incoming.state,
                incarnation=max(incoming.incarnation, cur.incarnation),
                last_change_tick=tick,
            )
            self.members[nid] = updated
            if updated.state == MemberState.SUSPECT:
                self._suspect_since[nid] = tick
            else:
                self._suspect_since.pop(nid, None)
            self.enqueue_gossip(updated)
            return True
        return False

    def _next_probe_target(self) -> str | None:
        if not self._probe_order:
            candidates = [nid for nid in self.all_nodes if nid != self.node_id]
            self.rng.shuffle(candidates)
            self._probe_order = candidates
        while self._probe_order:
            cand = self._probe_order.pop()
            if cand != self.node_id:
                return cand
        return None

    def _send_swim(self, send_fn: SendFn, dst: str, kind: str, payload: dict[str, Any]) -> None:
        full = dict(payload)
        full["gossip"] = self._drain_gossip()
        send_fn(Message(src=self.node_id, dst=dst, kind=kind, payload=full))

    def on_tick(self, tick: int, send_fn: SendFn) -> None:
        # 1. Check in-flight direct & indirect probes
        for seq in list(self._inflight.keys()):
            entry = self._inflight[seq]
            target = entry["target"]
            if entry["stage"] == "direct":
                if tick - entry["sent_tick"] >= self.ping_timeout:
                    helpers = [
                        nid
                        for nid in self.alive_nodes()
                        if nid != self.node_id and nid != target
                    ]
                    self.rng.shuffle(helpers)
                    chosen = helpers[: self.indirect_k]
                    if chosen:
                        entry["stage"] = "indirect"
                        entry["indirect_sent_tick"] = tick
                        for helper in chosen:
                            self._send_swim(
                                send_fn,
                                helper,
                                "SWIM_PING_REQ",
                                {"target": target, "origin_seq": seq, "origin": self.node_id},
                            )
                    else:
                        del self._inflight[seq]
                        self.mark_suspect(target, tick)
            else:
                if tick - entry["indirect_sent_tick"] >= self.indirect_timeout:
                    del self._inflight[seq]
                    self.mark_suspect(target, tick)

        # 2. Clean up stale relay entries
        for rseq in list(self._relay_pending.keys()):
            if tick - self._relay_pending[rseq]["sent_tick"] >= self.ping_timeout + self.indirect_timeout:
                del self._relay_pending[rseq]

        # 3. Promote expired SUSPECT members to DEAD
        for nid in list(self._suspect_since.keys()):
            if self.members.get(nid) and self.members[nid].state == MemberState.SUSPECT:
                if tick - self._suspect_since[nid] >= self.suspect_timeout:
                    self.mark_dead(nid, tick)
            else:
                self._suspect_since.pop(nid, None)

        # 4. Initiate periodic direct probe
        if tick >= self._next_ping_tick:
            self._next_ping_tick = tick + self.ping_interval
            target = self._next_probe_target()
            if target is not None:
                self._ping_seq += 1
                seq = self._ping_seq
                self._inflight[seq] = {
                    "target": target,
                    "sent_tick": tick,
                    "stage": "direct",
                    "indirect_sent_tick": tick,
                }
                self._send_swim(send_fn, target, "SWIM_PING", {"seq": seq})

    def handle_message(self, msg: Message, tick: int, send_fn: SendFn) -> bool:
        """Handle SWIM messages; return True if consumed."""
        if not msg.kind.startswith("SWIM_"):
            return False

        for raw in msg.payload.get("gossip", []):
            self.apply_update(MemberInfo.from_dict(raw, tick=tick), tick)

        if msg.kind == "SWIM_PING":
            seq = int(msg.payload["seq"])
            self._send_swim(send_fn, msg.src, "SWIM_ACK", {"seq": seq, "target": self.node_id})
            return True

        if msg.kind == "SWIM_PING_REQ":
            target = str(msg.payload["target"])
            origin = str(msg.payload["origin"])
            origin_seq = int(msg.payload["origin_seq"])
            self._ping_seq += 1
            relay_seq = self._ping_seq
            self._relay_pending[relay_seq] = {
                "origin": origin,
                "target": target,
                "origin_seq": origin_seq,
                "sent_tick": tick,
            }
            self._send_swim(send_fn, target, "SWIM_PING", {"seq": relay_seq})
            return True

        if msg.kind == "SWIM_ACK":
            seq = int(msg.payload["seq"])
            if seq in self._inflight:
                del self._inflight[seq]
                return True
            relay = self._relay_pending.pop(seq, None)
            if relay is not None:
                self._send_swim(
                    send_fn,
                    relay["origin"],
                    "SWIM_ACK",
                    {"seq": relay["origin_seq"], "target": relay["target"]},
                )
            return True

        return True
