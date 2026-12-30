from __future__ import annotations

import heapq
from dataclasses import dataclass

from .errors import InvalidGraphError
from .graph import FlowNetwork


@dataclass
class FlowResult:
    max_flow: int
    total_cost: int
    edge_flows: list[int]
    potentials: list[int]
    feasible: bool = True
    iterations: int = 0


@dataclass
class CirculationResult:
    feasible: bool
    total_cost: int
    edge_flows: list[int]
    potentials: list[int]


def has_negative_cycle(network: FlowNetwork) -> bool:
    raise NotImplementedError("has_negative_cycle not implemented")


def find_negative_cycle(network: FlowNetwork) -> list[int] | None:
    raise NotImplementedError("find_negative_cycle not implemented")


def min_cost_max_flow(
    network: FlowNetwork,
    source: int,
    sink: int,
    *,
    max_flow_limit: int | None = None,
    detect_negative_cycles: bool = True,
) -> FlowResult:
    if source == sink:
        raise InvalidGraphError("source and sink must differ")
    n = network.num_nodes
    adj: list[list[list[int]]] = [[] for _ in range(n)]
    refs: list[tuple[int, int]] = []
    for e in network.edges:
        fwd_idx = len(adj[e.src])
        rev_idx = len(adj[e.dst])
        adj[e.src].append([e.dst, e.capacity, e.cost, rev_idx])
        adj[e.dst].append([e.src, 0, -e.cost, fwd_idx])
        refs.append((e.src, fwd_idx))

    pi = [0] * n
    INF = 10**30
    total_flow = 0
    total_cost = 0
    iters = 0
    while True:
        dist = [INF] * n
        prev_v = [-1] * n
        prev_e = [-1] * n
        dist[source] = 0
        pq = [(0, source)]
        while pq:
            d, u = heapq.heappop(pq)
            if d != dist[u]:
                continue
            for ei, (v, cap, cost, _) in enumerate(adj[u]):
                if cap <= 0:
                    continue
                nd = d + cost + pi[u] - pi[v]
                if nd < dist[v]:
                    dist[v] = nd
                    prev_v[v] = u
                    prev_e[v] = ei
                    heapq.heappush(pq, (nd, v))
        if dist[sink] == INF:
            break
        for v in range(n):
            if dist[v] < INF:
                pi[v] += dist[v]
        aug = INF
        v = sink
        while v != source:
            u = prev_v[v]
            aug = min(aug, adj[u][prev_e[v]][1])
            v = u
        v = sink
        while v != source:
            u = prev_v[v]
            e = adj[u][prev_e[v]]
            e[1] -= aug
            adj[v][e[3]][1] += aug
            v = u
        total_flow += aug
        total_cost += aug * (pi[sink] - pi[source])
        iters += 1

    flows = [network.edges[i].capacity - adj[u][ei][1] for i, (u, ei) in enumerate(refs)]
    return FlowResult(total_flow, total_cost, flows, pi, True, iters)


def min_cost_circulation(network: FlowNetwork) -> CirculationResult:
    raise NotImplementedError("min_cost_circulation not implemented")
