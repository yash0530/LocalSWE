from __future__ import annotations

import math
import random
import threading

import pytest

from ratelimit import (
    DistributedRateLimiter,
    FakeClock,
    HierarchicalRateLimiter,
    MonotonicGuard,
    SlidingWindowCounter,
    SlidingWindowLog,
    TokenBucket,
)


# ---------------------------------------------------------------------------
# Clock & MonotonicGuard tests
# ---------------------------------------------------------------------------


def test_monotonic_guard_backward_jump_and_nan():
    g = MonotonicGuard(100.0)
    assert g.sample(105.0) == (5.0, 0.0)
    assert g.sample(80.0) == (0.0, 25.0)  # backward jump!
    # Next forward tick resumes immediately (no permanent lockout!).
    assert g.sample(82.0) == (2.0, 0.0)
    with pytest.raises(ValueError):
        g.sample(math.nan)
    with pytest.raises(ValueError):
        g.sample(math.inf)


def test_token_bucket_ignores_ntp_wall_clock_jumps():
    clk = FakeClock(monotonic=10.0, wall=1_700_000_000.0)
    b = TokenBucket(rate=10.0, capacity=5.0, clock=clk)
    for _ in range(5):
        assert b.allow().allowed is True
    assert b.allow().allowed is False
    # Huge forward wall jump MUST NOT leak burst tokens!
    clk.jump_wall(3600.0)
    assert b.allow().allowed is False
    # Huge backward wall jump MUST NOT cause negative refill or lockout!
    clk.jump_wall(-86400.0)
    assert b.allow().allowed is False
    clk.advance_monotonic(0.1)
    assert b.allow().allowed is True


def test_token_bucket_non_monotonic_source_no_negative_no_lockout():
    clk = FakeClock(monotonic=100.0)
    b = TokenBucket(rate=10.0, capacity=10.0, clock=clk, initial_tokens=5.0)
    # Jump monotonic clock backward by 50s!
    clk.set_monotonic(50.0)
    assert abs(b.available() - 5.0) < 1e-9  # zero negative refill, zero burst leak!
    # Advance by 0.2s -> immediately refills +2.0 (no 50s lockout!).
    clk.advance_monotonic(0.2)
    assert abs(b.available() - 7.0) < 1e-9


def test_token_bucket_burst_cap_after_idle():
    clk = FakeClock()
    b = TokenBucket(rate=100.0, capacity=10.0, clock=clk)
    assert b.allow(10.0).allowed is True
    clk.advance(10000.0)
    assert b.available() == 10.0
    assert b.allow(10.0).allowed is True
    assert b.allow(0.01).allowed is False


def test_token_bucket_exact_boundary_precision():
    clk = FakeClock()
    b = TokenBucket(rate=10.0, capacity=1.0, clock=clk, initial_tokens=0.0)
    # 10 increments of 0.1s suffer IEEE-754 sum drift (0.9999999999999999).
    for _ in range(9):
        clk.advance(0.1)
        if b.available() < 1.0 - 1e-12:
            assert b.allow().allowed is False
    clk.advance(0.1)
    assert b.allow().allowed is True


def test_token_bucket_cost_validation():
    b = TokenBucket(rate=1.0, capacity=5.0, clock=FakeClock())
    for bad in (-1.0, math.nan, math.inf):
        with pytest.raises(ValueError):
            b.allow(bad)
    d = b.allow(6.0)
    assert d.allowed is False and d.retry_after == math.inf
    assert b.available() == 5.0


def test_token_bucket_dynamic_rate_not_retroactive():
    clk = FakeClock()
    b = TokenBucket(rate=1.0, capacity=100.0, clock=clk, initial_tokens=0.0)
    clk.advance(10.0)
    # Switch rate from 1/s to 100/s at t=10: must accrue ONLY 10 tokens from [0,10], not 1000!
    b.set_rate(100.0)
    assert abs(b.available() - 10.0) < 1e-9
    clk.advance(0.5)
    assert abs(b.available() - 60.0) < 1e-9


def test_token_bucket_dynamic_capacity_clamps():
    clk = FakeClock()
    b = TokenBucket(rate=10.0, capacity=20.0, clock=clk)
    b.set_capacity(5.0)
    assert b.available() == 5.0
    clk.advance(10.0)
    assert b.available() == 5.0


def test_token_bucket_zero_rate_fixed_quota():
    clk = FakeClock()
    b = TokenBucket(rate=0.0, capacity=3.0, clock=clk)
    assert b.allow(3.0).allowed is True
    clk.advance(999.0)
    d = b.allow(1.0)
    assert d.allowed is False and d.retry_after == math.inf


def test_token_bucket_thundering_herd_atomic():
    clk = FakeClock()
    b = TokenBucket(rate=0.0, capacity=50.0, clock=clk)
    barrier = threading.Barrier(20)
    allowed_count = 0
    mu = threading.Lock()

    def worker():
        nonlocal allowed_count
        barrier.wait()
        local = 0
        for _ in range(10):
            if b.try_acquire(1.0):
                local += 1
        with mu:
            allowed_count += local

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert allowed_count == 50
    assert b.available() == 0.0


def test_token_bucket_refund_capped():
    b = TokenBucket(rate=0.0, capacity=5.0, clock=FakeClock())
    assert b.allow(4.0).allowed is True
    assert b.refund(10.0) == 5.0


# ---------------------------------------------------------------------------
# SlidingWindowLog & SlidingWindowCounter tests
# ---------------------------------------------------------------------------


def test_sliding_log_ignores_wall_clock_and_exact_boundary():
    clk = FakeClock(monotonic=0.0, wall=1_700_000_000.0)
    sw = SlidingWindowLog(limit=3, window_seconds=10.0, clock=clk)
    assert sw.allow().allowed is True
    clk.advance(2.0)
    assert sw.allow().allowed is True
    clk.advance(2.0)
    assert sw.allow().allowed is True
    # NTP jump backward/forward MUST have zero effect!
    clk.jump_wall(-10000.0)
    assert sw.allow().allowed is False
    clk.jump_wall(20000.0)
    assert sw.allow().allowed is False
    # At t=9.99: still 3 events in window
    clk.advance_monotonic(5.99)
    assert sw.allow().allowed is False
    # At t=10.0: first event (t=0) expires -> 1 slot opens!
    clk.advance_monotonic(0.01)
    assert sw.allow().allowed is True
    assert sw.allow().allowed is False


def test_sliding_log_backward_monotonic_preserves_ttl():
    clk = FakeClock(monotonic=100.0)
    sw = SlidingWindowLog(limit=2, window_seconds=10.0, clock=clk)
    assert sw.allow(2).allowed is True
    clk.advance_monotonic(4.0)  # observe t=104 -> 6s remaining
    assert sw.current_usage() == 2
    clk.set_monotonic(10.0)  # backward jump by 94s!
    assert sw.allow().allowed is False  # no free reset!
    clk.advance_monotonic(5.9)  # 0.1s remaining
    assert sw.allow().allowed is False
    clk.advance_monotonic(0.2)  # past 6s remaining -> unlocked (no 94s lockout!)
    assert sw.allow(2).allowed is True


def test_sliding_log_thundering_herd():
    clk = FakeClock()
    sw = SlidingWindowLog(limit=40, window_seconds=10.0, clock=clk)
    barrier = threading.Barrier(16)
    ok = 0
    mu = threading.Lock()

    def worker():
        nonlocal ok
        barrier.wait()
        local = sum(1 for _ in range(10) if sw.allow().allowed)
        with mu:
            ok += local

    ts = [threading.Thread(target=worker) for _ in range(16)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=5.0)
    assert ok == 40


def test_sliding_counter_bounded_memory_and_overlap():
    clk = FakeClock()
    swc = SlidingWindowCounter(limit=10, window_seconds=10.0, num_buckets=10, clock=clk)
    assert swc.allow(10).allowed is True
    assert swc.allow(1).allowed is False
    # Halfway through the oldest bucket expiration at t=10.5 -> ~5.0 usage remaining.
    clk.advance(10.5)
    usage = swc.current_usage()
    assert 4.9 <= usage <= 5.1
    assert swc.allow(5).allowed is True
    assert swc.allow(1).allowed is False
    clk.advance(0.6)  # bucket 0 expired, bucket 10 (5 allowed at t=10.5) remains
    assert abs(swc.current_usage() - 5.0) < 1e-9
    clk.advance(10.5)  # bucket 10 also expires cleanly
    assert swc.current_usage() == 0.0
    # Stress: many ticks still keep bounded bucket count <= num_buckets + 1
    for _ in range(500):
        clk.advance(0.3)
        swc.allow(1)
        assert len(swc._buckets) <= 11


def test_sliding_counter_backward_monotonic_and_wall_jump():
    clk = FakeClock(monotonic=50.0)
    swc = SlidingWindowCounter(limit=5, window_seconds=10.0, num_buckets=10, clock=clk)
    assert swc.allow(5).allowed is True
    clk.jump_wall(-9999.0)
    assert swc.allow(1).allowed is False
    clk.set_monotonic(5.0)  # backward monotonic jump
    assert swc.allow(1).allowed is False
    clk.advance_monotonic(11.1)
    assert swc.allow(5).allowed is True


# ---------------------------------------------------------------------------
# HierarchicalRateLimiter conservation & borrowing tests
# ---------------------------------------------------------------------------


def test_hierarchy_global_cap_enforced():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=10.0, root_capacity=10.0, clock=clk)
    h.add_node("a", rate=8.0, capacity=8.0)
    h.add_node("b", rate=8.0, capacity=8.0)
    assert h.admit("a", 6.0).allowed is True
    d = h.admit("b", 5.0)
    assert d.allowed is False
    assert "ancestor_cap:root" in d.reason
    # Atomic denial: b must NOT have lost tokens!
    assert abs(h.available("b") - 8.0) < 1e-9
    assert h.admit("b", 4.0).allowed is True
    assert h.available("root") == 0.0


def test_hierarchy_borrows_unused_sibling_quota_respecting_reserve():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=10.0, root_capacity=10.0, clock=clk)
    h.add_node("a", rate=5.0, capacity=5.0, borrowable=True)
    h.add_node("b", rate=5.0, capacity=5.0, min_reserve=2.0)
    assert h.admit("a", 5.0).reason == "own_quota"
    # b has 5.0 available, 2.0 reserved -> only 3.0 lendable!
    d_borrow = h.admit("a", 3.0)
    assert d_borrow.allowed is True and d_borrow.reason == "borrowed"
    assert abs(h.available("b") - 2.0) < 1e-9
    # Cannot borrow into b's min_reserve!
    assert h.admit("a", 0.1).allowed is False
    assert abs(h.available("b") - 2.0) < 1e-9


def test_hierarchy_non_borrowable_and_max_borrow():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=20.0, root_capacity=20.0, clock=clk)
    h.add_node("strict", rate=5.0, capacity=5.0, borrowable=False)
    h.add_node("capped", rate=5.0, capacity=5.0, borrowable=True, max_borrow=2.0)
    h.add_node("idle", rate=10.0, capacity=10.0)
    assert h.admit("strict", 5.0).allowed is True
    assert h.admit("strict", 1.0).allowed is False
    assert h.admit("capped", 5.0).allowed is True
    assert h.admit("capped", 3.0).allowed is False  # exceeds max_borrow=2.0
    assert h.admit("capped", 2.0).allowed is True


def test_hierarchy_three_level_conservation():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=10.0, root_capacity=10.0, clock=clk)
    h.add_node("us", rate=10.0, capacity=10.0)
    h.add_node("t1", rate=4.0, capacity=4.0, parent="us")
    h.add_node("t2", rate=4.0, capacity=4.0, parent="us")
    total_ok = 0.0
    for _ in range(15):
        if h.admit("t1", 1.0).allowed:
            total_ok += 1.0
        if h.admit("t2", 1.0).allowed:
            total_ok += 1.0
    assert total_ok == 10.0
    assert h.available("root") == 0.0
    assert h.available("us") == 0.0


def test_hierarchy_parent_unallocated_headroom_borrow():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=10.0, root_capacity=10.0, clock=clk)
    h.add_node("a", rate=3.0, capacity=3.0, borrowable=True)
    h.add_node("b", rate=3.0, capacity=3.0, min_reserve=3.0)
    # root has 4.0 unallocated headroom; b's 3.0 is fully reserved!
    assert h.admit("a", 3.0).reason == "own_quota"
    assert h.admit("a", 4.0).reason == "borrowed"
    assert abs(h.available("b") - 3.0) < 1e-9
    assert h.admit("a", 1.0).allowed is False


def test_hierarchy_conservation_under_concurrency():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=0.0, root_capacity=100.0, clock=clk)
    for i in range(4):
        h.add_node(f"t{i}", rate=0.0, capacity=40.0)
    barrier = threading.Barrier(12)
    accepted = 0
    mu = threading.Lock()

    def worker(idx: int):
        nonlocal accepted
        barrier.wait()
        local = sum(1 for _ in range(25) if h.admit(f"t{idx % 4}", 1.0).allowed)
        with mu:
            accepted += local

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert accepted == 100
    assert h.available("root") == 0.0


# ---------------------------------------------------------------------------
# DistributedRateLimiter partition / heal / convergence tests
# ---------------------------------------------------------------------------


def test_cluster_bounded_mode_split_brain_zero_over_admission():
    clk = FakeClock()
    c = DistributedRateLimiter(["n1", "n2", "n3"], rate=30.0, capacity=30.0, clock=clk, over_admission_mode="bounded")
    c.partition([["n1"], ["n2"], ["n3"]])
    # Each isolated node gets strictly 10 burst tokens!
    admitted = 0
    for nid in ("n1", "n2", "n3"):
        for _ in range(20):
            if c.allow(nid, 1.0).allowed:
                admitted += 1
    assert admitted == 30
    clk.advance(1.0)
    for nid in ("n1", "n2", "n3"):
        for _ in range(20):
            if c.allow(nid, 1.0).allowed:
                admitted += 1
    assert admitted == 60
    c.heal()
    c.gossip_round()
    assert c.converged() is True


def test_cluster_available_mode_overdraft_debt_and_heal():
    clk = FakeClock()
    c = DistributedRateLimiter(["n1", "n2"], rate=10.0, capacity=10.0, clock=clk, over_admission_mode="available")
    c.partition([["n1"], ["n2"]])
    # Both nodes accept full capacity during split-brain (20 total, overdraft=10).
    for _ in range(10):
        assert c.allow("n1", 1.0).allowed is True
        assert c.allow("n2", 1.0).allowed is True
    assert c.total_admitted() == 20.0
    c.heal()
    c.gossip_round()
    assert c.converged() is True
    assert abs(c.current_tokens("n1") - (-10.0)) < 1e-9
    # Must pause admission until debt is repaid!
    clk.advance(0.5)
    assert c.allow("n1", 1.0).allowed is False
    clk.advance(0.6)  # total 1.1s -> refilled 11 tokens -> net +1.0!
    assert c.allow("n1", 1.0).allowed is True
    c.gossip_round()
    assert c.allow("n2", 1.0).allowed is False


def test_cluster_idle_partition_no_false_debt():
    clk = FakeClock()
    c = DistributedRateLimiter(["active", "idle"], rate=10.0, capacity=10.0, clock=clk, over_admission_mode="available")
    c.partition([["active"], ["idle"]])
    # Active consumes steadily at 10/s for 5 seconds (50 tokens). Idle does nothing.
    for _ in range(50):
        assert c.allow("active", 1.0).allowed is True
        clk.advance(0.1)
    c.heal()
    c.gossip_round()
    assert c.converged() is True
    # Idle node MUST NOT suffer -40 false debt! Active stayed at steady state (10.0 tokens).
    assert abs(c.current_tokens("idle") - 10.0) < 1e-6
    assert c.allow("idle", 1.0).allowed is True


def test_cluster_sync_pair_blocked_while_partitioned():
    clk = FakeClock()
    c = DistributedRateLimiter(["a", "b", "c"], rate=10.0, capacity=10.0, clock=clk)
    c.partition([["a", "b"], ["c"]])
    assert c.sync_pair("a", "b") is True
    assert c.sync_pair("a", "c") is False
    assert c.sync_pair("b", "c") is False


def test_cluster_no_lost_concurrent_admissions():
    clk = FakeClock()
    c = DistributedRateLimiter(["a", "b"], rate=0.0, capacity=10.0, clock=clk, over_admission_mode="available")
    c.partition([["a"], ["b"]])
    assert c.allow("a", 4.0).allowed is True
    assert c.allow("b", 3.0).allowed is True
    c.heal()
    c.gossip_round()
    assert c.converged() is True
    # Remaining MUST be 10 - 4 - 3 = 3.0 (naive max() gave 7.0!).
    assert abs(c.current_tokens("a") - 3.0) < 1e-9
    assert abs(c.current_tokens("b") - 3.0) < 1e-9


def test_cluster_backward_clock_jump_safe():
    clk = FakeClock(monotonic=50.0)
    c = DistributedRateLimiter(["a", "b"], rate=10.0, capacity=10.0, clock=clk)
    assert c.allow("a", 10.0).allowed is True
    c.gossip_round()
    clk.set_monotonic(10.0)  # jump back 40s
    assert c.allow("b", 1.0).allowed is False
    clk.advance_monotonic(0.5)
    assert abs(c.current_tokens("a") - 5.0) < 1e-9
    assert c.allow("b", 5.0).allowed is True


# ---------------------------------------------------------------------------
# 60-seed randomized stress tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(60))
def test_stress_60_seeds_skew_hierarchy_and_cluster(seed: int):
    rng = random.Random(seed)
    clk = FakeClock(monotonic=rng.uniform(0.0, 500.0), wall=1_700_000_000.0)

    # 1. TokenBucket invariant under wild NTP jumps & random monotonic jumps.
    rate = rng.uniform(1.0, 20.0)
    cap = rng.uniform(5.0, 30.0)
    tb = TokenBucket(rate=rate, capacity=cap, clock=clk)
    admitted = 0.0
    total_forward = 0.0
    for _ in range(25):
        if rng.random() < 0.25:
            clk.jump_wall(rng.uniform(-10000.0, 10000.0))
        if rng.random() < 0.15:
            clk.set_monotonic(clk.now() - rng.uniform(0.1, 20.0))
        else:
            dt = rng.uniform(0.0, 0.5)
            clk.advance_monotonic(dt)
            total_forward += dt
        cost = rng.uniform(0.5, 4.0)
        d = tb.allow(cost)
        if d.allowed:
            admitted += cost
        assert 0.0 <= tb.available() <= cap + 1e-9
    assert admitted <= cap + rate * total_forward + 1e-6

    # 2. Hierarchical conservation invariant under borrowing + forward ticks.
    h_clk = FakeClock()
    r_rate, r_cap = 20.0, 20.0
    h = HierarchicalRateLimiter(root_rate=r_rate, root_capacity=r_cap, clock=h_clk)
    h.add_node("t1", rate=12.0, capacity=12.0, borrowable=True, min_reserve=rng.uniform(0.0, 3.0))
    h.add_node("t2", rate=12.0, capacity=12.0, borrowable=True, min_reserve=rng.uniform(0.0, 3.0))
    h_admitted = 0.0
    h_elapsed = 0.0
    for _ in range(25):
        dt = rng.uniform(0.0, 0.2)
        h_clk.advance(dt)
        h_elapsed += dt
        node = rng.choice(["t1", "t2"])
        cost = rng.uniform(1.0, 5.0)
        if h.admit(node, cost).allowed:
            h_admitted += cost
        assert h.available("root") >= -1e-9
        assert h.available("t1") >= -1e-9
        assert h.available("t2") >= -1e-9
    assert h_admitted <= r_cap + r_rate * h_elapsed + 1e-6

    # 3. Cluster split-brain heal convergence invariant (bounded mode).
    c_clk = FakeClock()
    c_rate, c_cap = 30.0, 30.0
    c = DistributedRateLimiter(["a", "b", "c"], rate=c_rate, capacity=c_cap, clock=c_clk, over_admission_mode="bounded")
    c_elapsed = 0.0
    c.partition([["a"], ["b", "c"]])
    for _ in range(15):
        dt = rng.uniform(0.0, 0.15)
        c_clk.advance(dt)
        c_elapsed += dt
        c.allow(rng.choice(["a", "b", "c"]), rng.uniform(0.5, 3.0))
        c.gossip_round()
    c.heal()
    c.gossip_round()
    assert c.converged() is True
    assert c.total_admitted() <= c_cap + c_rate * c_elapsed + 1e-6
