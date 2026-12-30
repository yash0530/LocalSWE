import random
import pytest

from cluster import (
    ClusterNode,
    HintStore,
    MemberInfo,
    MemberState,
    MerkleTree,
    Network,
    QuorumConfig,
    SwimMembership,
    ValueRecord,
    Version,
    bucket_for_key,
    compute_sync_diff,
)


def _make_cluster(
    n_nodes: int = 5,
    n_rep: int = 3,
    r: int = 2,
    w: int = 2,
    *,
    seed: int = 0,
    drop_rate: float = 0.0,
    dup_rate: float = 0.0,
    min_delay: int = 1,
    max_delay: int = 2,
):
    ids = [f"n{i}" for i in range(n_nodes)]
    net = Network(
        seed=seed,
        drop_rate=drop_rate,
        dup_rate=dup_rate,
        min_delay=min_delay,
        max_delay=max_delay,
    )
    q = QuorumConfig(n=n_rep, r=r, w=w)
    nodes = {
        nid: ClusterNode(nid, ids, q, net, seed=seed * 31 + i, num_buckets=16)
        for i, nid in enumerate(ids)
    }
    return net, nodes


# ---------------------------------------------------------------------------
# 1. Quorum validation & strict overlap
# ---------------------------------------------------------------------------


def test_quorum_overlap_validation():
    with pytest.raises(ValueError):
        QuorumConfig(n=4, r=2, w=2).validate()
    with pytest.raises(ValueError):
        QuorumConfig(n=3, r=1, w=2).validate()
    with pytest.raises(ValueError):
        QuorumConfig(n=5, r=2, w=3).validate()
    QuorumConfig(n=3, r=2, w=2).validate()
    QuorumConfig(n=5, r=3, w=3).validate()
    QuorumConfig(n=4, r=3, w=2).validate()


def test_strict_quorum_rejects_insufficient_acks():
    net, nodes = _make_cluster(n_nodes=3, n_rep=3, r=2, w=2, seed=10)
    # Isolate n1 and n2 from n0; n0 can only talk to itself (1 ack < w=2)
    net.isolate("n0")
    res = nodes["n0"].client_put("k1", "should-fail", max_ticks=10)
    assert not res.ok
    assert res.acks < 2

    get_res = nodes["n0"].client_get("k1", max_ticks=10)
    assert not get_res.ok
    assert get_res.acks < 2


def test_strict_quorum_rejects_sloppy_hints_as_primary_acks():
    net, nodes = _make_cluster(n_nodes=4, n_rep=3, r=2, w=2, seed=15)
    key = "strict-no-hints"
    pref = nodes["n0"].preference_list(key, 3)
    coordinator = pref[0]
    down_a, down_b = pref[1], pref[2]

    # Mark two primaries suspected at coordinator and isolate them; 4th stand-in node stays healthy
    nodes[coordinator].swim.mark_suspect(down_a, 1)
    nodes[coordinator].swim.mark_suspect(down_b, 1)
    net.isolate(down_a)
    net.isolate(down_b)

    strict_res = nodes[coordinator].client_put(key, "must-fail", allow_sloppy=False, max_ticks=15)
    assert not strict_res.ok
    assert strict_res.acks < 2

    sloppy_res = nodes[coordinator].client_put(key, "ok-sloppy", allow_sloppy=True, max_ticks=15)
    assert sloppy_res.ok
    assert sloppy_res.acks + sloppy_res.hint_acks >= 2


# ---------------------------------------------------------------------------
# 2. Consistent preference lists (no split-brain routing on view divergence)
# ---------------------------------------------------------------------------


def test_preference_list_invariant_under_membership_views():
    net, nodes = _make_cluster(n_nodes=5, n_rep=3, r=2, w=2, seed=21)
    keys = [f"user:{i}" for i in range(40)]
    baseline = {k: nodes["n0"].preference_list(k, 3) for k in keys}

    # Diverge SWIM views across nodes drastically
    nodes["n0"].swim.mark_suspect("n1", 1)
    nodes["n0"].swim.mark_dead("n2", 2)
    nodes["n3"].swim.mark_suspect("n4", 1)
    nodes["n3"].swim.mark_dead("n0", 2)

    for k in keys:
        for nid, node in nodes.items():
            assert node.preference_list(k, 3) == baseline[k], (
                f"node {nid} diverged preference list for {k}"
            )
        assert len(set(baseline[k])) == 3


# ---------------------------------------------------------------------------
# 3. SWIM stale-incarnation rejection, refutation, and reincarnation
# ---------------------------------------------------------------------------


def test_swim_stale_incarnation_and_state_precedence():
    ids = ["n0", "n1", "n2", "n3"]
    s0 = SwimMembership("n0", ids, seed=1)

    # Advance n1 to incarnation 5 ALIVE in s0's view
    assert s0.apply_update(MemberInfo("n1", MemberState.ALIVE, incarnation=5), tick=1)
    assert s0.state_of("n1") == MemberState.ALIVE
    assert s0.members["n1"].incarnation == 5

    # Stale SUSPECT/DEAD at lower incarnations must be ignored
    assert not s0.apply_update(MemberInfo("n1", MemberState.SUSPECT, incarnation=4), tick=2)
    assert not s0.apply_update(MemberInfo("n1", MemberState.DEAD, incarnation=0), tick=3)
    assert s0.state_of("n1") == MemberState.ALIVE
    assert s0.members["n1"].incarnation == 5

    # Same incarnation respects ALIVE < SUSPECT < DEAD
    assert s0.apply_update(MemberInfo("n1", MemberState.SUSPECT, incarnation=5), tick=4)
    assert s0.state_of("n1") == MemberState.SUSPECT
    assert not s0.apply_update(MemberInfo("n1", MemberState.ALIVE, incarnation=5), tick=5)
    assert s0.apply_update(MemberInfo("n1", MemberState.DEAD, incarnation=5), tick=6)
    assert s0.state_of("n1") == MemberState.DEAD


def test_swim_self_refutation_bumps_incarnation():
    ids = ["n0", "n1", "n2", "n3"]
    s0 = SwimMembership("n0", ids, seed=1)
    s1 = SwimMembership("n1", ids, seed=2)

    # Self-refutation when incoming SUSPECT/DEAD has higher incarnation
    assert s1.incarnation == 0
    assert s1.apply_update(MemberInfo("n1", MemberState.SUSPECT, incarnation=7), tick=7)
    assert s1.incarnation > 7
    assert s1.state_of("n1") == MemberState.ALIVE

    s1.apply_update(MemberInfo("n1", MemberState.DEAD, incarnation=20), tick=8)
    assert s1.incarnation > 20
    assert s1.state_of("n1") == MemberState.ALIVE

    # Higher incarnation ALIVE from remote advances local incarnation
    prev_inc = s1.incarnation
    s1.apply_update(MemberInfo("n1", MemberState.ALIVE, incarnation=prev_inc + 5), tick=9)
    assert s1.incarnation >= prev_inc + 5

    # Applying refuted update heals s0 back to ALIVE
    s0.apply_update(MemberInfo("n1", MemberState.DEAD, incarnation=20), tick=8)
    assert s0.apply_update(s1.members["n1"], tick=10)
    assert s0.state_of("n1") == MemberState.ALIVE
    assert s0.members["n1"].incarnation == s1.incarnation


def test_swim_indirect_probe_over_asymmetric_partition():
    net, nodes = _make_cluster(n_nodes=5, n_rep=3, r=2, w=2, seed=55)
    # Block direct n0 -> n1, keep n0 <-> n2 <-> n1 intact
    net.partition("n0", "n1")
    net.drain(25, tick_nodes=True)
    # Indirect probes via n2/n3/n4 must keep n1 ALIVE at n0
    assert nodes["n0"].swim.state_of("n1") == MemberState.ALIVE


def test_swim_reincarnation_heals_isolated_node():
    net, nodes = _make_cluster(n_nodes=5, n_rep=3, r=2, w=2, seed=56)
    # Fully isolate n4 until others suspect/mark it DEAD
    net.isolate("n4")
    net.drain(50, tick_nodes=True)
    assert any(
        nodes[nid].swim.state_of("n4") in (MemberState.SUSPECT, MemberState.DEAD)
        for nid in ("n0", "n1", "n2", "n3")
    )

    # Reconnect and reincarnate n4; all nodes must converge to n4 ALIVE
    net.reconnect("n4")
    nodes["n4"].reincarnate(net.tick)
    net.drain(50, tick_nodes=True)
    for nid, node in nodes.items():
        assert node.swim.state_of("n4") == MemberState.ALIVE, (
            f"{nid} still sees n4 as {node.swim.state_of('n4')}"
        )


# ---------------------------------------------------------------------------
# 4. Hinted-handoff durability & version-safe removal
# ---------------------------------------------------------------------------


def test_hint_store_version_safe_removal():
    hs = HintStore()
    v1 = Version(1, "n0")
    v2 = Version(2, "n0")
    hs.add_hint("n2", "alpha", ValueRecord("first", v1), tick=1)
    hs.add_hint("n2", "alpha", ValueRecord("second", v2), tick=2)
    # Removing ack for stale v1 must NOT discard v2
    assert not hs.remove_hint("n2", "alpha", v1)
    assert hs.hint_count() == 1
    assert hs.hints_for("n2")[0].record.value == "second"
    # Removing ack for v2 succeeds
    assert hs.remove_hint("n2", "alpha", v2)
    assert hs.hint_count() == 0


def test_hinted_handoff_survives_dropped_delivery():
    net, nodes = _make_cluster(n_nodes=4, n_rep=3, r=2, w=2, seed=77)
    key = "handoff-key"
    pref = nodes["n0"].preference_list(key, 3)
    victim = pref[-1]
    coordinator = pref[0]

    # Mark victim suspected at coordinator and drop traffic to victim
    nodes[coordinator].swim.mark_suspect(victim, 1)
    net.isolate(victim)

    # Sloppy write stores a hint for victim
    res = nodes[coordinator].client_put(key, "durable-value", allow_sloppy=True, max_ticks=15)
    assert res.ok
    total_hints = sum(n.hint_store.hint_count() for n in nodes.values())
    assert total_hints >= 1

    # Find hint holder and temporarily allow only one-way? No: drop_rate=1.0 during replay
    net.reconnect(victim)
    for n in nodes.values():
        n.swim.apply_update(MemberInfo(victim, MemberState.ALIVE, incarnation=2), net.tick)
    net.drop_rate = 1.0
    for n in nodes.values():
        n.replay_hints(net.tick)
    # Because HINT_ACK was never received, hints MUST still be retained!
    assert sum(n.hint_store.hint_count() for n in nodes.values()) >= 1

    # Restore network and replay again: victim must receive the value and hints drain
    net.drop_rate = 0.0
    for _ in range(15):
        for n in nodes.values():
            n.replay_hints(net.tick)
        net.step(tick_nodes=False)
    rec = nodes[victim].storage.get(key)
    assert rec is not None and rec.value == "durable-value"
    assert sum(n.hint_store.hint_count() for n in nodes.values()) == 0


# ---------------------------------------------------------------------------
# 5. Merkle tree accuracy & read repair
# ---------------------------------------------------------------------------


def test_merkle_tree_captures_version_metadata():
    v1 = Version(1, "n0")
    v2 = Version(2, "n0")
    v2_other = Version(2, "n1")
    # Same value, different version timestamp or writer_id
    snap_a = {"k": ValueRecord("same", v1)}
    snap_b = {"k": ValueRecord("same", v2)}
    snap_c = {"k": ValueRecord("same", v2_other)}
    ta = MerkleTree.from_snapshot(snap_a, num_buckets=16)
    tb = MerkleTree.from_snapshot(snap_b, num_buckets=16)
    tc = MerkleTree.from_snapshot(snap_c, num_buckets=16)
    assert ta.root_hash != tb.root_hash
    assert tb.root_hash != tc.root_hash
    assert compute_sync_diff(ta, tb) == [bucket_for_key("k", 16)]
    assert compute_sync_diff(tb, tc) == [bucket_for_key("k", 16)]


def test_merkle_tree_diff_covers_all_buckets_including_right_children():
    v1 = Version(1, "n0")
    seen_buckets = set()
    i = 0
    while len(seen_buckets) < 16:
        key = f"bucket-probe-{i}"
        i += 1
        b = bucket_for_key(key, 16)
        if b in seen_buckets:
            continue
        seen_buckets.add(b)
        t1 = MerkleTree.from_snapshot({}, num_buckets=16)
        t2 = MerkleTree.from_snapshot({key: ValueRecord("x", v1)}, num_buckets=16)
        assert compute_sync_diff(t1, t2) == [b], f"missed bucket {b} for key {key}"
        assert compute_sync_diff(t2, t1) == [b], f"missed reverse bucket {b} for key {key}"


def test_read_repair_heals_missing_replica():
    net, nodes = _make_cluster(n_nodes=3, n_rep=3, r=3, w=2, seed=88)
    key = "repair-me"
    rec = ValueRecord("fresh", Version(5, "n0"))
    # Seed only n0 and n1; n2 is completely missing the key
    nodes["n0"].storage.apply(key, rec)
    nodes["n1"].storage.apply(key, rec)
    assert nodes["n2"].storage.get(key) is None

    res = nodes["n0"].client_get(key, max_ticks=15)
    assert res.ok and res.value == "fresh"
    net.drain(10, tick_nodes=False)

    repaired = nodes["n2"].storage.get(key)
    assert repaired is not None and repaired.value == "fresh" and repaired.version == rec.version


def test_read_repair_heals_stale_replica_and_breaks_version_tie():
    net, nodes = _make_cluster(n_nodes=3, n_rep=3, r=3, w=2, seed=89)
    key = "tie-break-key"
    v_old = ValueRecord("old", Version(3, "n9"))
    v_tie_lo = ValueRecord("lo", Version(5, "n1"))
    v_tie_hi = ValueRecord("hi", Version(5, "n2"))
    nodes["n0"].storage.apply(key, v_tie_lo)
    nodes["n1"].storage.apply(key, v_tie_hi)
    nodes["n2"].storage.apply(key, v_old)

    res = nodes["n0"].client_get(key, max_ticks=15)
    assert res.ok and res.value == "hi" and res.version == v_tie_hi.version
    net.drain(10, tick_nodes=False)

    for nid in ("n0", "n1", "n2"):
        got = nodes[nid].storage.get(key)
        assert got is not None and got.value == "hi" and got.version == v_tie_hi.version


# ---------------------------------------------------------------------------
# 6. 100-seed adversarial simulator (partitions, drops, dups, reincarnations)
# ---------------------------------------------------------------------------


def test_100_seed_adversarial_convergence_and_safety():
    for seed in range(100):
        rng = random.Random(seed)
        n_nodes = rng.choice([3, 4, 5])
        if n_nodes == 3:
            n_rep, r, w = 3, 2, 2
        elif n_nodes == 4:
            n_rep, r, w = 3, 2, 2
        else:
            n_rep, r, w = rng.choice([(3, 2, 2), (5, 3, 3)])

        net, nodes = _make_cluster(
            n_nodes=n_nodes,
            n_rep=n_rep,
            r=r,
            w=w,
            seed=seed,
            drop_rate=rng.uniform(0.0, 0.2),
            dup_rate=rng.uniform(0.0, 0.2),
            min_delay=1,
            max_delay=2,
        )
        ids = sorted(nodes.keys())
        keys = [f"k{i}" for i in range(6)]
        # Track highest acknowledged version per key (strict writes)
        acked_latest: dict[str, tuple[Version, str | None]] = {}
        # Track all acknowledged sloppy writes as well (must never be lost on convergence)
        sloppy_latest: dict[str, tuple[Version, str | None]] = {}
        # Track all issued writes to validate LWW winner integrity (unacked partial writes may win ties)
        all_issued: dict[tuple[str, Version], str | None] = {}

        # Phase 1: healthy baseline strict writes + read-your-writes
        for i in range(4):
            k = rng.choice(keys)
            val = f"s{seed}-base-{i}"
            writer = nodes[rng.choice(ids)]
            put_res = writer.client_put(k, val, allow_sloppy=False, max_ticks=15)
            if put_res.version is not None:
                all_issued[(k, put_res.version)] = val
            if put_res.ok and put_res.version is not None:
                prev = acked_latest.get(k)
                if prev is None or put_res.version.is_newer_than(prev[0]):
                    acked_latest[k] = (put_res.version, val)
                # Read-your-writes under zero-fault step
                old_drop = net.drop_rate
                net.drop_rate = 0.0
                reader = nodes[rng.choice(ids)]
                get_res = reader.client_get(k, max_ticks=15)
                net.drop_rate = old_drop
                assert get_res.ok, f"seed={seed}: RYW get failed for {k}"
                assert get_res.version is not None
                assert not acked_latest[k][0].is_newer_than(get_res.version), (
                    f"seed={seed}: RYW stale read for {k}: got {get_res.version}, expected >= {acked_latest[k][0]}"
                )

        # Phase 2: inject asymmetric partitions, drops, duplicates, and reincarnations
        a, b = rng.sample(ids, 2)
        net.partition_one_way(a, b)
        if rng.random() < 0.5:
            victim = rng.choice(ids)
            net.isolate(victim)
            net.drain(12, tick_nodes=True)
            net.reconnect(victim)
            nodes[victim].reincarnate(net.tick)

        for i in range(6):
            k = rng.choice(keys)
            val = f"s{seed}-adv-{i}" if rng.random() < 0.85 else None
            writer = nodes[rng.choice(ids)]
            allow_sloppy = (i % 2 == 1) and (n_nodes > n_rep or n_nodes == 3)
            put_res = writer.client_put(k, val, allow_sloppy=allow_sloppy, max_ticks=15)
            if put_res.version is not None:
                all_issued[(k, put_res.version)] = val
            if put_res.ok and put_res.version is not None:
                if allow_sloppy:
                    prev_s = sloppy_latest.get(k)
                    if prev_s is None or put_res.version.is_newer_than(prev_s[0]):
                        sloppy_latest[k] = (put_res.version, val)
                else:
                    prev = acked_latest.get(k)
                    if prev is None or put_res.version.is_newer_than(prev[0]):
                        acked_latest[k] = (put_res.version, val)
            net.step(tick_nodes=True)

        # Verify strict preference lists never diverged
        for k in keys:
            refs = {tuple(n.preference_list(k, n_rep)) for n in nodes.values()}
            assert len(refs) == 1, f"seed={seed}: split-brain pref list for {k}: {refs}"

        # Phase 3: heal partitions and disable drops; run hinted handoff + Merkle anti-entropy
        net.heal_all()
        net.drop_rate = 0.0
        net.dup_rate = 0.0
        for nid in ids:
            nodes[nid].reincarnate(net.tick)

        for round_idx in range(3):
            for nid in ids:
                nodes[nid].replay_hints(net.tick)
            for i in range(len(ids)):
                nodes[ids[i]].start_merkle_sync(ids[(i + 1) % len(ids)])
            net.drain(20, tick_nodes=True)

        # Assert full SWIM convergence
        for nid, node in nodes.items():
            assert node.swim.alive_nodes() == ids, (
                f"seed={seed}: {nid} did not converge SWIM alive set: {node.swim.alive_nodes()}"
            )

        # Assert zero lost acknowledged writes (both strict and sloppy) & full replica convergence
        merged_expected: dict[str, tuple[Version, str | None]] = dict(acked_latest)
        for k, pair in sloppy_latest.items():
            if k not in merged_expected or pair[0].is_newer_than(merged_expected[k][0]):
                merged_expected[k] = pair

        root_hashes = {node.merkle_tree().root_hash for node in nodes.values()}
        assert len(root_hashes) == 1, f"seed={seed}: Merkle trees did not converge"

        for k, (exp_ver, exp_val) in merged_expected.items():
            for nid, node in nodes.items():
                rec = node.storage.get(k)
                assert rec is not None, f"seed={seed}: {nid} lost acked write for {k}"
                assert not exp_ver.is_newer_than(rec.version), (
                    f"seed={seed}: {nid} regressed acked write for {k}: got {rec.version}, expected >= {exp_ver}"
                )
                assert (k, rec.version) in all_issued and rec.value == all_issued[(k, rec.version)], (
                    f"seed={seed}: {nid} corrupted value for {k}: got {rec}"
                )

        # Hints should all be drained after healing
        assert sum(n.hint_store.hint_count() for n in nodes.values()) == 0, (
            f"seed={seed}: undrained hints remain after heal"
        )
