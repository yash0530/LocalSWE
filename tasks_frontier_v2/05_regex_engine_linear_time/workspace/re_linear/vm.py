"""Regex matcher execution engine."""

from __future__ import annotations

from typing import Any, Iterator

from .parser import Anchor, Alt, CharClass, Dot, Empty, Group, Literal, Repeat, Seq
from .compiler import Program


class Match:
    """Represents a successful regex match."""

    def __init__(self, string: str, pos: int, endpos: int, slots: list[int]) -> None:
        self.string = string
        self.pos = pos
        self.endpos = endpos
        self._slots = tuple(slots)

    def start(self, group: int = 0) -> int:
        idx = group * 2
        if group < 0 or idx >= len(self._slots):
            raise IndexError(f"no such group: {group}")
        return self._slots[idx]

    def end(self, group: int = 0) -> int:
        idx = group * 2 + 1
        if group < 0 or idx >= len(self._slots):
            raise IndexError(f"no such group: {group}")
        return self._slots[idx]

    def span(self, group: int = 0) -> tuple[int, int]:
        return (self.start(group), self.end(group))

    def group(self, *indices: int) -> Any:
        if not indices:
            return self._single_group(0)
        if len(indices) == 1:
            return self._single_group(indices[0])
        return tuple(self._single_group(i) for i in indices)

    def _single_group(self, index: int) -> str | None:
        s, e = self.span(index)
        if s < 0 or e < 0:
            return None
        return self.string[s:e]

    def groups(self, default: Any = None) -> tuple[Any, ...]:
        n = len(self._slots) // 2 - 1
        out: list[Any] = []
        for g in range(1, n + 1):
            val = self._single_group(g)
            out.append(default if val is None else val)
        return tuple(out)


def _match_class(ch: str, cls: CharClass) -> bool:
    code = ord(ch)
    matched = any(ord(lo) <= code <= ord(hi) for lo, hi in cls.ranges)
    return (not matched) if cls.negated else matched


def _bt(node: object, text: str, sp: int, endpos: int, slots: list[int], cont: list[object]) -> list[int] | None:
    if isinstance(node, Empty):
        return _run_cont(text, sp, endpos, slots, cont)
    if isinstance(node, Literal):
        if sp < endpos and text[sp] == node.char:
            return _run_cont(text, sp + 1, endpos, slots, cont)
        return None
    if isinstance(node, Dot):
        if sp < endpos and text[sp] != "\n":
            return _run_cont(text, sp + 1, endpos, slots, cont)
        return None
    if isinstance(node, CharClass):
        if sp < endpos and _match_class(text[sp], node):
            return _run_cont(text, sp + 1, endpos, slots, cont)
        return None
    if isinstance(node, Anchor):
        if node.kind == "^":
            if sp == 0:
                return _run_cont(text, sp, endpos, slots, cont)
            return None
        if node.kind == "$":
            if sp == len(text):
                return _run_cont(text, sp, endpos, slots, cont)
            return None
    if isinstance(node, Seq):
        if not node.items:
            return _run_cont(text, sp, endpos, slots, cont)
        return _bt(node.items[0], text, sp, endpos, slots, list(node.items[1:]) + cont)
    if isinstance(node, Alt):
        for b in node.branches:
            res = _bt(b, text, sp, endpos, list(slots), cont)
            if res is not None:
                return res
        return None
    if isinstance(node, Group):
        s2 = list(slots)
        s2[node.index * 2] = sp
        return _bt(node.expr, text, sp, endpos, s2, [("__close__", node.index)] + cont)
    if isinstance(node, Repeat):
        # Backtracking repetition step
        def step(pos: int, cur_slots: list[int], count: int) -> list[int] | None:
            if count < node.min_count:
                return _bt(node.expr, text, pos, endpos, cur_slots, [("__rep__", node, count + 1, pos)] + cont)
            if node.max_count is not None and count >= node.max_count:
                return _run_cont(text, pos, endpos, cur_slots, cont)
            if node.greedy:
                res = _bt(node.expr, text, pos, endpos, list(cur_slots), [("__rep__", node, count + 1, pos)] + cont)
                if res is not None:
                    return res
                return _run_cont(text, pos, endpos, cur_slots, cont)
            else:
                res = _run_cont(text, pos, endpos, list(cur_slots), cont)
                if res is not None:
                    return res
                return _bt(node.expr, text, pos, endpos, cur_slots, [("__rep__", node, count + 1, pos)] + cont)

        return step(sp, slots, 0)
    raise TypeError(f"Unknown AST node: {node!r}")


def _run_cont(text: str, sp: int, endpos: int, slots: list[int], cont: list[object]) -> list[int] | None:
    if not cont:
        return slots
    head, rest = cont[0], cont[1:]
    if isinstance(head, tuple) and head[0] == "__close__":
        s2 = list(slots)
        s2[head[1] * 2 + 1] = sp
        return _run_cont(text, sp, endpos, s2, rest)
    if isinstance(head, tuple) and head[0] == "__endcheck__":
        if sp == endpos:
            return _run_cont(text, sp, endpos, slots, rest)
        return None
    if isinstance(head, tuple) and head[0] == "__rep__":
        _, node, count, prev_pos = head
        if count > node.min_count and sp == prev_pos:
            return _run_cont(text, sp, endpos, slots, rest)
        if count < node.min_count:
            return _bt(node.expr, text, sp, endpos, slots, [("__rep__", node, count + 1, sp)] + rest)
        if node.max_count is not None and count >= node.max_count:
            return _run_cont(text, sp, endpos, slots, rest)
        if node.greedy:
            res = _bt(node.expr, text, sp, endpos, list(slots), [("__rep__", node, count + 1, sp)] + rest)
            if res is not None:
                return res
            return _run_cont(text, sp, endpos, slots, rest)
        else:
            res = _run_cont(text, sp, endpos, list(slots), rest)
            if res is not None:
                return res
            return _bt(node.expr, text, sp, endpos, slots, [("__rep__", node, count + 1, sp)] + rest)
    return _bt(head, text, sp, endpos, slots, rest)


class Pattern:
    """Compiled regex pattern."""

    def __init__(self, pattern: str, num_groups: int, program: Program) -> None:
        self.pattern = pattern
        self.groups = num_groups
        self._program = program

    def _run(self, text: str, pos: int, endpos: int, anchored: bool, full: bool) -> Match | None:
        n = len(text)
        pos = max(0, min(pos, n))
        endpos = max(pos, min(endpos, n))
        cont: list[object] = [("__endcheck__",)] if full else []
        starts = [pos] if anchored else list(range(pos, endpos + 1))
        for start in starts:
            slots = [-1] * (2 * (self.groups + 1))
            slots[0] = start
            res = _bt(self._program.ast, text, start, endpos, slots, cont)
            if res is not None:
                res[1] = res[1] if res[1] >= 0 else start
                # Wait: compute end properly using wrapper group
                wrapped = Group(0, self._program.ast)
                res2 = _bt(wrapped, text, start, endpos, slots, cont)
                if res2 is not None:
                    return Match(text, pos, endpos, res2)
        return None

    def search(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        ep = len(text) if endpos is None else endpos
        return self._run(text, pos, ep, anchored=False, full=False)

    def match(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        ep = len(text) if endpos is None else endpos
        return self._run(text, pos, ep, anchored=True, full=False)

    def fullmatch(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        ep = len(text) if endpos is None else endpos
        return self._run(text, pos, ep, anchored=True, full=True)

    def finditer(self, text: str, pos: int = 0, endpos: int | None = None) -> Iterator[Match]:
        ep = len(text) if endpos is None else min(endpos, len(text))
        cur = max(0, pos)
        while cur <= ep:
            m = self.search(text, cur, ep)
            if m is None:
                break
            yield m
            if m.end() == m.start():
                cur = m.end() + 1
            else:
                cur = m.end()
