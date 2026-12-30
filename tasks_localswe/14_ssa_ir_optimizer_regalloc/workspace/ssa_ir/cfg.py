from __future__ import annotations

import copy
from dataclasses import dataclass, field


def to_i32(x: int) -> int:
    return ((x + 0x80000000) & 0xFFFFFFFF) - 0x80000000


BINOP_NAMES = frozenset(
    {"add", "sub", "mul", "and", "or", "xor", "shl", "shr", "lt", "le", "eq", "ne"}
)
UNOP_NAMES = frozenset({"neg", "not"})


def eval_binop(op: str, lhs: int, rhs: int) -> int:
    a = to_i32(lhs)
    b = to_i32(rhs)
    if op == "add":
        return to_i32(a + b)
    if op == "sub":
        return to_i32(a - b)
    if op == "mul":
        return to_i32(a * b)
    if op == "and":
        return to_i32(a & b)
    if op == "or":
        return to_i32(a | b)
    if op == "xor":
        return to_i32(a ^ b)
    if op == "shl":
        return to_i32(a << (b & 15))
    if op == "shr":
        return to_i32(a >> (b & 15))
    if op == "lt":
        return 1 if a < b else 0
    if op == "le":
        return 1 if a <= b else 0
    if op == "eq":
        return 1 if a == b else 0
    if op == "ne":
        return 1 if a != b else 0
    raise ValueError(f"unknown binop: {op}")


def eval_unop(op: str, src: int) -> int:
    a = to_i32(src)
    if op == "neg":
        return to_i32(-a)
    if op == "not":
        return 1 if a == 0 else 0
    raise ValueError(f"unknown unop: {op}")


@dataclass(frozen=True)
class Var:
    name: str

    def __repr__(self) -> str:
        return f"Var({self.name!r})"


@dataclass(frozen=True)
class Const:
    value: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", to_i32(self.value))

    def __repr__(self) -> str:
        return f"Const({self.value})"


Operand = Var | Const


@dataclass
class Copy:
    dst: str
    src: Operand

    def defs(self) -> list[str]:
        return [self.dst]

    def uses(self) -> list[str]:
        return [self.src.name] if isinstance(self.src, Var) else []


@dataclass
class BinOp:
    dst: str
    op: str
    lhs: Operand
    rhs: Operand

    def defs(self) -> list[str]:
        return [self.dst]

    def uses(self) -> list[str]:
        out: list[str] = []
        if isinstance(self.lhs, Var):
            out.append(self.lhs.name)
        if isinstance(self.rhs, Var):
            out.append(self.rhs.name)
        return out


@dataclass
class UnOp:
    dst: str
    op: str
    src: Operand

    def defs(self) -> list[str]:
        return [self.dst]

    def uses(self) -> list[str]:
        return [self.src.name] if isinstance(self.src, Var) else []


@dataclass
class Phi:
    dst: str
    args: dict[str, Operand] = field(default_factory=dict)

    def defs(self) -> list[str]:
        return [self.dst]

    def uses(self) -> list[str]:
        return [op.name for op in self.args.values() if isinstance(op, Var)]


@dataclass
class Load:
    dst: str
    slot: int

    def defs(self) -> list[str]:
        return [self.dst]

    def uses(self) -> list[str]:
        return []


@dataclass
class Store:
    slot: int
    src: Operand

    def defs(self) -> list[str]:
        return []

    def uses(self) -> list[str]:
        return [self.src.name] if isinstance(self.src, Var) else []


Instr = Copy | BinOp | UnOp | Phi | Load | Store


@dataclass
class Jump:
    target: str

    def succs(self) -> list[str]:
        return [self.target]

    def uses(self) -> list[str]:
        return []


@dataclass
class Branch:
    cond: Operand
    then_label: str
    else_label: str

    def succs(self) -> list[str]:
        if self.then_label == self.else_label:
            return [self.then_label]
        return [self.then_label, self.else_label]

    def uses(self) -> list[str]:
        return [self.cond.name] if isinstance(self.cond, Var) else []


@dataclass
class Return:
    value: Operand

    def succs(self) -> list[str]:
        return []

    def uses(self) -> list[str]:
        return [self.value.name] if isinstance(self.value, Var) else []


Terminator = Jump | Branch | Return


@dataclass
class BasicBlock:
    label: str
    instrs: list[Instr] = field(default_factory=list)
    term: Terminator = field(default_factory=lambda: Return(Const(0)))


@dataclass
class Function:
    name: str
    params: list[str]
    entry: str
    blocks: dict[str, BasicBlock]

    def clone(self) -> "Function":
        return copy.deepcopy(self)

    def succs(self, label: str) -> list[str]:
        blk = self.blocks[label]
        seen: set[str] = set()
        out: list[str] = []
        for s in blk.term.succs():
            if s not in seen:
                seen.add(s)
                out.append(s)
        return out

    def preds(self, *, only_reachable: bool = False) -> dict[str, list[str]]:
        active = self.reachable_blocks() if only_reachable else set(self.blocks.keys())
        pred_sets: dict[str, set[str]] = {lbl: set() for lbl in self.blocks}
        for lbl in active:
            for s in self.succs(lbl):
                if s in pred_sets:
                    pred_sets[s].add(lbl)
        return {lbl: sorted(ps) for lbl, ps in pred_sets.items()}

    def reachable_blocks(self) -> set[str]:
        visited: set[str] = set()
        if self.entry not in self.blocks:
            return visited
        stack = [self.entry]
        while stack:
            cur = stack.pop()
            if cur in visited or cur not in self.blocks:
                continue
            visited.add(cur)
            for s in self.succs(cur):
                if s not in visited:
                    stack.append(s)
        return visited

    def rpo(self) -> list[str]:
        """Reverse post-order of reachable blocks starting at entry."""
        visited: set[str] = set()
        post: list[str] = []
        if self.entry not in self.blocks:
            return post

        # Iterative DFS to avoid recursion limit on deep CFGs
        stack: list[tuple[str, int]] = [(self.entry, 0)]
        visited.add(self.entry)
        while stack:
            lbl, idx = stack[-1]
            succs = self.succs(lbl)
            if idx < len(succs):
                stack[-1] = (lbl, idx + 1)
                nxt = succs[idx]
                if nxt not in visited and nxt in self.blocks:
                    visited.add(nxt)
                    stack.append((nxt, 0))
            else:
                post.append(lbl)
                stack.pop()
        post.reverse()
        return post

    def is_critical_edge(self, u: str, v: str) -> bool:
        preds_map = self.preds()
        return len(self.succs(u)) > 1 and len(preds_map.get(v, [])) > 1

    def all_vars(self) -> set[str]:
        out = set(self.params)
        for blk in self.blocks.values():
            for ins in blk.instrs:
                out.update(ins.defs())
                out.update(ins.uses())
            out.update(blk.term.uses())
        return out

    def fresh_label(self, prefix: str) -> str:
        if prefix not in self.blocks:
            return prefix
        i = 0
        while f"{prefix}_{i}" in self.blocks:
            i += 1
        return f"{prefix}_{i}"

    def fresh_var(self, prefix: str, used: set[str]) -> str:
        i = 0
        while True:
            cand = f"{prefix}_{i}"
            if cand not in used:
                used.add(cand)
                return cand
            i += 1
