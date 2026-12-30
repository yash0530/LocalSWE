from cluster import ClusterNode, MemberState, MerkleTree, Network, QuorumConfig


def _build_cluster(n_nodes: int = 3, r: int = 2, w: int = 2, seed: int = 1):
    ids = [f"n{i}" for i in range(n_nodes)]
    net = Network(seed=seed, drop_rate=0.0, dup_rate=0.0, min_delay=1, max_delay=1)
    q = QuorumConfig(n=n_nodes, r=r, w=w)
    nodes = {nid: ClusterNode(nid, ids, q, net, seed=seed + i) for i, nid in enumerate(ids)}
    return net, nodes


def test_happy_path_put_and_get():
    net, nodes = _build_cluster(3, 2, 2, seed=42)
    put_res = nodes["n0"].client_put("alpha", "hello")
    assert put_res.ok
    assert put_res.value == "hello"

    get_res = nodes["n1"].client_get("alpha")
    assert get_res.ok
    assert get_res.value == "hello"


def test_happy_path_overwrite_and_tombstone():
    net, nodes = _build_cluster(3, 2, 2, seed=7)
    assert nodes["n0"].client_put("k", "v1").ok
    net.drain(5, tick_nodes=False)
    assert nodes["n2"].client_put("k", "v2").ok
    net.drain(5, tick_nodes=False)
    res = nodes["n1"].client_get("k")
    assert res.ok and res.value == "v2"

    assert nodes["n0"].client_put("k", None).ok
    net.drain(5, tick_nodes=False)
    del_res = nodes["n2"].client_get("k")
    assert del_res.ok and del_res.value is None


def test_healthy_swim_membership_stays_alive():
    net, nodes = _build_cluster(5, 3, 3, seed=99)
    net.drain(25, tick_nodes=True)
    for node in nodes.values():
        assert node.swim.alive_nodes() == sorted(nodes.keys())
        for nid in nodes:
            assert node.swim.state_of(nid) == MemberState.ALIVE


def test_identical_merkle_trees_have_no_diff():
    net, nodes = _build_cluster(3, 2, 2, seed=3)
    for i in range(10):
        assert nodes["n0"].client_put(f"key-{i}", f"val-{i}").ok
        net.drain(5, tick_nodes=False)
    trees = [n.merkle_tree() for n in nodes.values()]
    assert trees[0].root_hash == trees[1].root_hash == trees[2].root_hash
    assert trees[0].diff_buckets(trees[1].tree_hashes()) == []
