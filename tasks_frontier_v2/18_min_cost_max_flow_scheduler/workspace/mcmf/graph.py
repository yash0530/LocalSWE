from __future__ import annotations

from dataclasses import dataclass

from .errors import InvalidGraphError


@dataclass(frozen=True)
class Edge:
    edge_id: int
    src: int
    dst: int
    capacity: int
    cost: int
    lower_bound: int = 0
    label: str = ""


class FlowNetwork:
    """Directed flow network supporting integer capacities, [lo, hi] bounds, costs, and node demands.

    Demand sign convention: ``in_flow(v) - out_flow(v) == demand[v]``.
    """

    def __init__(self, num_nodes: int = 0) -> None:
        if not isinstance(num_nodes, int) or isinstance(num_nodes, bool) or num_nodes < 0:
            raise InvalidGraphError(f"num_nodes must be a non-negative integer, got {num_nodes!r}")
        self.num_nodes = num_nodes
        self.edges: list[Edge] = []
        self.demands: list[int] = [0] * num_nodes

    def add_node(self) -> int:
        idx = self.num_nodes
        self.num_nodes += 1
        self.demands.append(0)
        return idx

    def _check_node(self, node: int) -> None:
        if not isinstance(node, int) or isinstance(node, bool) or not (0 <= node < self.num_nodes):
            raise InvalidGraphError(f"node index out of range: {node!r} (num_nodes={self.num_nodes})")

    def add_edge(
        self,
        src: int,
        dst: int,
        capacity: int,
        cost: int = 0,
        lower_bound: int = 0,
        label: str = "",
    ) -> int:
        self._check_node(src)
        self._check_node(dst)
        for name, val in (("capacity", capacity), ("cost", cost), ("lower_bound", lower_bound)):
            if not isinstance(val, int) or isinstance(val, bool):
                raise InvalidGraphError(f"{name} must be an integer, got {val!r}")
        if capacity < 0:
            raise InvalidGraphError(f"capacity must be >= 0, got {capacity}")
        if lower_bound < 0 or lower_bound > capacity:
            raise InvalidGraphError(f"lower_bound must satisfy 0 <= {lower_bound} <= {capacity}")
        eid = len(self.edges)
        self.edges.append(Edge(eid, src, dst, capacity, cost, lower_bound, label))
        return eid

    def set_demand(self, node: int, demand: int) -> None:
        self._check_node(node)
        if not isinstance(demand, int) or isinstance(demand, bool):
            raise InvalidGraphError(f"demand must be an integer, got {demand!r}")
        self.demands[node] = demand

    def get_demand(self, node: int) -> int:
        self._check_node(node)
        return self.demands[node]

    def clone(self) -> "FlowNetwork":
        copy = FlowNetwork(self.num_nodes)
        copy.demands = list(self.demands)
        copy.edges = list(self.edges)
        return copy

    def validate_flow(
        self,
        edge_flows: list[int],
        *,
        source: int | None = None,
        sink: int | None = None,
        require_demands: bool = False,
    ) -> tuple[bool, str]:
        if len(edge_flows) != len(self.edges):
            return False, f"expected {len(self.edges)} edge flows, got {len(edge_flows)}"
        balance = [0] * self.num_nodes
        for e, f in zip(self.edges, edge_flows):
            if not isinstance(f, int) or isinstance(f, bool):
                return False, f"edge {e.edge_id} flow must be int"
            if f < e.lower_bound or f > e.capacity:
                return False, f"edge {e.edge_id} flow {f} outside [{e.lower_bound}, {e.capacity}]"
            balance[e.src] -= f
            balance[e.dst] += f
        if require_demands:
            for v in range(self.num_nodes):
                if balance[v] != self.demands[v]:
                    return False, f"node {v} balance {balance[v]} != demand {self.demands[v]}"
        elif source is not None and sink is not None:
            for v in range(self.num_nodes):
                if v in (source, sink):
                    continue
                if balance[v] != 0:
                    return False, f"node {v} not conserved: balance={balance[v]}"
            if balance[source] + balance[sink] != 0:
                return False, f"source/sink imbalance: {balance[source]} vs {balance[sink]}"
        return True, "ok"
