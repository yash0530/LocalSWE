#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
from pathlib import Path

# 1. Fix QuorumConfig.validate() in cluster/types.py (strict overlap r + w > n)
types_path = Path("cluster/types.py")
types_src = types_path.read_text()
old_q = "if self.r + self.w < self.n:"
new_q = "if self.r + self.w <= self.n:"
assert old_q in types_src, "quorum validate snippet not found"
types_path.write_text(types_src.replace(old_q, new_q, 1))

# 2. Fix HintStore.remove_hint() in cluster/storage.py (version-checked removal)
storage_path = Path("cluster/storage.py")
storage_src = storage_path.read_text()
old_rm = """    def remove_hint(self, target_id: str, key: str, version: Version) -> bool:
        hkey = (target_id, key)
        if hkey in self._hints:
            del self._hints[hkey]
            return True
        return False"""
new_rm = """    def remove_hint(self, target_id: str, key: str, version: Version) -> bool:
        hkey = (target_id, key)
        existing = self._hints.get(hkey)
        if existing is not None and not existing.record.version.is_newer_than(version):
            del self._hints[hkey]
            return True
        return False"""
assert old_rm in storage_src, "remove_hint snippet not found"
storage_path.write_text(storage_src.replace(old_rm, new_rm, 1))

# 3. Fix MerkleTree leaf digest & diff_buckets right-child index in cluster/merkle.py
merkle_path = Path("cluster/merkle.py")
merkle_src = merkle_path.read_text()
old_leaf = """    canonical = [
        {
            "key": k,
            "value": rec.value,
        }
        for k, rec in sorted(entries, key=lambda item: item[0])
    ]"""
new_leaf = """    canonical = [
        {
            "key": k,
            "value": rec.value,
            "timestamp": rec.version.timestamp,
            "writer_id": rec.version.writer_id,
        }
        for k, rec in sorted(entries, key=lambda item: item[0])
    ]"""
assert old_leaf in merkle_src, "leaf digest snippet not found"
merkle_src = merkle_src.replace(old_leaf, new_leaf, 1)

old_walk = "walk(level + 1, idx * 2 + 2)"
new_walk = "walk(level + 1, idx * 2 + 1)"
assert old_walk in merkle_src, "walk right-child snippet not found"
merkle_src = merkle_src.replace(old_walk, new_walk, 1)
merkle_path.write_text(merkle_src)

# 4. Fix SWIM incarnation refutation & precedence in cluster/swim.py
swim_path = Path("cluster/swim.py")
swim_src = swim_path.read_text()
old_refute = """                if incoming.incarnation >= self.incarnation:
                    self.incarnation += 1"""
new_refute = """                if incoming.incarnation >= self.incarnation:
                    self.incarnation = max(self.incarnation, incoming.incarnation) + 1"""
assert old_refute in swim_src, "swim refute snippet not found"
swim_src = swim_src.replace(old_refute, new_refute, 1)

old_merge = """        if incoming.incarnation > cur.incarnation or incoming.state > cur.state:
            updated = MemberInfo(
                node_id=nid,
                state=incoming.state,
                incarnation=max(incoming.incarnation, cur.incarnation),
                last_change_tick=tick,
            )"""
new_merge = """        if incoming.incarnation < cur.incarnation:
            return False
        if incoming.incarnation > cur.incarnation or (
            incoming.incarnation == cur.incarnation and incoming.state > cur.state
        ):
            updated = MemberInfo(
                node_id=nid,
                state=incoming.state,
                incarnation=incoming.incarnation,
                last_change_tick=tick,
            )"""
assert old_merge in swim_src, "swim merge snippet not found"
swim_src = swim_src.replace(old_merge, new_merge, 1)
swim_path.write_text(swim_src)

# 5. Fix preference_list, quorum thresholds, read repair, and hinted-handoff replay in cluster/node.py
node_path = Path("cluster/node.py")
node_src = node_path.read_text()

replacements = [
    (
        """        alive = set(self.swim.alive_nodes())
        chosen: list[str] = []
        for offset in range(len(self._ring)):
            nid = self._ring[(start + offset) % len(self._ring)][1]
            if nid in alive and nid not in chosen:
                chosen.append(nid)
                if len(chosen) >= target_n:
                    break""",
        """        chosen: list[str] = []
        for offset in range(len(self._ring)):
            nid = self._ring[(start + offset) % len(self._ring)][1]
            if nid not in chosen:
                chosen.append(nid)
                if len(chosen) >= target_n:
                    break""",
    ),
    (
        """            total = acks + hint_acks if allow_sloppy else acks
            if total >= self.quorum.w - 1:""",
        """            total = acks + hint_acks if allow_sloppy else acks
            if total >= self.quorum.w:""",
    ),
    (
        """        for replica, rec in responses.items():
            if rec is None:
                continue
            if winner.version.is_newer_than(rec.version):""",
        """        for replica, rec in responses.items():
            if rec is None or winner.version.is_newer_than(rec.version):""",
    ),
    (
        """        for _ in range(max_ticks):
            self.network.step(tick_nodes=False)
            state = self._pending_gets[req_id]
            if len(state["responses"]) >= self.quorum.r - 1:
                break
        state = self._pending_gets[req_id]
        state["done"] = True
        if len(state["responses"]) < self.quorum.r - 1:""",
        """        for _ in range(max_ticks):
            self.network.step(tick_nodes=False)
            state = self._pending_gets[req_id]
            if len(state["responses"]) >= self.quorum.r:
                break
        state = self._pending_gets[req_id]
        state["done"] = True
        if len(state["responses"]) < self.quorum.r:""",
    ),
    (
        """            if self.swim.state_of(hint.target_id) == MemberState.ALIVE:
                self._send(
                    Message(
                        src=self.node_id,
                        dst=hint.target_id,
                        kind="HINT_DELIVER",
                        payload={"key": hint.key, "record": hint.record.to_dict()},
                    )
                )
                self.hint_store.remove_hint(hint.target_id, hint.key, hint.record.version)
                sent += 1""",
        """            if self.swim.state_of(hint.target_id) == MemberState.ALIVE:
                self._send(
                    Message(
                        src=self.node_id,
                        dst=hint.target_id,
                        kind="HINT_DELIVER",
                        payload={"key": hint.key, "record": hint.record.to_dict()},
                    )
                )
                sent += 1""",
    ),
]

for old, new in replacements:
    assert old in node_src, f"expected snippet not found in cluster/node.py:\n{old}"
    node_src = node_src.replace(old, new, 1)

node_path.write_text(node_src)
PY
