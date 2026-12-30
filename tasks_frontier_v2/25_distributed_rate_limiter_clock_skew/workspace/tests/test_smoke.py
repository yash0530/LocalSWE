from ratelimit import (
    DistributedRateLimiter,
    FakeClock,
    HierarchicalRateLimiter,
    SlidingWindowLog,
    TokenBucket,
)


def test_token_bucket_basic():
    clk = FakeClock()
    b = TokenBucket(rate=10.0, capacity=5.0, clock=clk)
    for _ in range(5):
        assert b.allow().allowed is True
    assert b.allow().allowed is False
    clk.advance(0.2)
    assert b.allow().allowed is True


def test_sliding_window_basic():
    clk = FakeClock()
    sw = SlidingWindowLog(limit=3, window_seconds=1.0, clock=clk)
    assert sw.allow().allowed is True
    assert sw.allow().allowed is True
    assert sw.allow().allowed is True
    assert sw.allow().allowed is False
    clk.advance(1.0)
    assert sw.allow().allowed is True


def test_hierarchy_basic():
    clk = FakeClock()
    h = HierarchicalRateLimiter(root_rate=10.0, root_capacity=10.0, clock=clk)
    h.add_node("t1", rate=5.0, capacity=5.0)
    assert h.admit("t1", 3.0).allowed is True
    assert h.total_admitted("t1") == 3.0


def test_cluster_basic():
    clk = FakeClock()
    c = DistributedRateLimiter(["n1", "n2"], rate=10.0, capacity=10.0, clock=clk)
    assert c.allow("n1", 4.0).allowed is True
    c.gossip_round()
    assert c.converged() is True
