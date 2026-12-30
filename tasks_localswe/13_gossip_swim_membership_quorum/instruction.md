# Task: Fix SWIM Membership, Quorum Consistency, Hinted Handoff, and Merkle Anti-Entropy

You are given a Python >=3.11 distributed key-value cluster simulator under `cluster/`:

- `cluster/types.py` — core types (`MemberState`, `MemberInfo`, `Version`, `ValueRecord`, `Hint`, `Message`, `QuorumConfig`, `ClientResult`).
- `cluster/network.py` — deterministic discrete-tick simulated network with partitions, packet drops, duplicates, and delays.
- `cluster/storage.py` — LWW key-value store (`KVStorage`) and durable hint buffer (`HintStore`).
- `cluster/merkle.py` — fixed-depth binary Merkle tree for anti-entropy divergence detection.
- `cluster/swim.py` — SWIM failure detector (`ALIVE` / `SUSPECT` / `DEAD`), indirect probing (`PING_REQ`), piggyback gossip dissemination, and incarnation-based refutation.
- `cluster/node.py` — `ClusterNode` implementing consistent-hash preference lists, strict/sloppy quorum reads and writes, read repair, hinted-handoff replay, and Merkle anti-entropy sync.

The happy-path smoke test suite currently passes:

```bash
pytest tests/test_smoke.py
```

However, under adversarial network conditions (asymmetric partitions, dropped/reordered/duplicated messages, node restarts/reincarnations, tight quorum configurations, and concurrent updates), the cluster exhibits safety and convergence failures.

## Engineering Specification

1. **Consistent Preference Lists (`cluster/node.py`)**
   - `preference_list(key, n)` must deterministically select the first `n` distinct physical nodes clockwise on the consistent hash ring computed over the full static cluster membership (`self.all_nodes`), never changing ownership solely because a node's local failure detector suspects or marks peers dead.

2. **SWIM Membership & Incarnation Refutation (`cluster/swim.py`)**
   - Membership state precedence for `target != self.node_id`:
     - Higher `incarnation` unconditionally supersedes lower `incarnation`.
     - At equal `incarnation`, precedence is `ALIVE < SUSPECT < DEAD`.
     - Lower `incarnation` updates must be ignored.
   - For `target == self.node_id`:
     - Incoming `SUSPECT` or `DEAD` updates with `incoming.incarnation >= self.incarnation` must trigger refutation: bump `self.incarnation` strictly above `incoming.incarnation` (`max(self.incarnation, incoming.incarnation) + 1`), keep self `ALIVE`, and disseminate the updated `ALIVE` record via gossip.
     - Incoming `ALIVE` updates with `incoming.incarnation > self.incarnation` must advance `self.incarnation` so subsequent refutations remain strictly newer.
   - Nodes restarting/reincarnating via `reincarnate()` must advance their incarnation and gossip `ALIVE`.

3. **Quorum Validation & Overlap (`cluster/types.py`, `cluster/node.py`)**
   - `QuorumConfig.validate()` must enforce `1 <= r <= n`, `1 <= w <= n`, and strict quorum overlap `r + w > n`.
   - `client_put(key, value, allow_sloppy=False)`:
     - When `allow_sloppy=False`, must succeed only when at least `w` **primary** replicas in `preference_list(key, n)` acknowledge the write. Hints stored for unreachable/suspected primaries must never substitute for primary acknowledgments in strict mode.
     - When `allow_sloppy=True`, hint acknowledgments from stand-in nodes may count toward `w`.
   - `client_get(key)`:
     - Must require at least `r` primary replica responses from `preference_list(key, n)`.
     - Must return the record with the highest `Version` (`(timestamp, writer_id)`).

4. **Hinted-Handoff Replay (`cluster/storage.py`, `cluster/node.py`)**
   - Hints must remain in `HintStore` until the target replica explicitly acknowledges delivery with `HINT_ACK`.
   - Removing an acknowledged hint must only delete the hint if the currently stored hint's `Version` is less than or equal to the acknowledged `Version` (newer concurrent writes for the same `(target_id, key)` must be preserved).

5. **Merkle Anti-Entropy & Read Repair (`cluster/merkle.py`, `cluster/node.py`)**
   - Merkle leaf hashes must capture the full canonical record state including `key`, `value`, `version.timestamp`, and `version.writer_id`.
   - `MerkleTree.diff_buckets(remote_hashes)` must recursively descend all differing internal nodes (both left and right children) and return all differing leaf bucket indices.
   - Read repair on `client_get` must repair every responding primary replica that is stale **or** missing the key (`None`).

## Constraints

- Pure Python stdlib + `pytest` only.
- Do not modify `tests/test_smoke.py`.
- Keep all public module paths, class names, and method signatures intact.
