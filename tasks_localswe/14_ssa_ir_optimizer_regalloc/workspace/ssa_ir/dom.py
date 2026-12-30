from __future__ import annotations

from dataclasses import dataclass

from .cfg import Function


@dataclass
class DominanceInfo:
    entry: str
    rpo: list[str]
    rpo_index: dict[str, int]
    idom: dict[str, str | None]
    dom_tree_children: dict[str, list[str]]
    df: dict[str, set[str]]


def compute_dominance(fn: Function) -> DominanceInfo:
    """Compute immediate dominators, dominator tree, and dominance frontiers."""
    rpo = fn.rpo()
    rpo_index = {b: i for i, b in enumerate(rpo)}
    rpo_set = set(rpo)
    preds_map = fn.preds(only_reachable=True)

    idom: dict[str, str | None] = {fn.entry: None}

    def intersect(b1: str, b2: str) -> str:
        f1, f2 = b1, b2
        while f1 != f2:
            while rpo_index[f1] > rpo_index[f2]:
                nxt = idom.get(f1)
                if nxt is None:
                    return fn.entry
                f1 = nxt
            while rpo_index[f2] > rpo_index[f1]:
                nxt = idom.get(f2)
                if nxt is None:
                    return fn.entry
                f2 = nxt
        return f1

    for b in rpo[1:]:
        processed = [p for p in preds_map[b] if p in rpo_set and p in idom]
        if not processed:
            continue
        new_idom = processed[0]
        for p in processed[1:]:
            new_idom = intersect(p, new_idom)
        idom[b] = new_idom

    children: dict[str, list[str]] = {b: [] for b in rpo}
    for b in rpo:
        parent = idom.get(b)
        if parent is not None and parent in children:
            children[parent].append(b)
    for b in children:
        children[b].sort()

    df: dict[str, set[str]] = {b: set() for b in rpo}
    for b in rpo:
        ps = [p for p in preds_map[b] if p in rpo_set]
        if len(ps) >= 2:
            for p in ps:
                runner = p
                if runner != idom.get(b):
                    df[runner].add(b)

    return DominanceInfo(
        entry=fn.entry,
        rpo=rpo,
        rpo_index=rpo_index,
        idom=idom,
        dom_tree_children=children,
        df=df,
    )


def dominates(dom: DominanceInfo, a: str, b: str) -> bool:
    """Return True if block a dominates block b."""
    if a == b:
        return True
    cur: str | None = b
    visited: set[str] = set()
    while cur is not None and cur not in visited:
        visited.add(cur)
        if cur == a:
            return True
        cur = dom.idom.get(cur)
    return False


def iterated_df(dom: DominanceInfo, blocks: set[str]) -> set[str]:
    """Compute iterated dominance frontier DF+(blocks)."""
    result: set[str] = set()
    for b in blocks:
        result.update(dom.df.get(b, set()))
    return result
