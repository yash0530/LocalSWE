#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > re_linear/parser.py
"""Regex pattern parser producing an AST."""

from __future__ import annotations

from dataclasses import dataclass


class RegexError(ValueError):
    """Raised when a regular expression pattern is syntactically invalid."""


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Literal:
    char: str


@dataclass(frozen=True)
class Dot:
    pass


@dataclass(frozen=True)
class Anchor:
    kind: str  # '^' or '$'


@dataclass(frozen=True)
class CharClass:
    ranges: tuple[tuple[str, str], ...]
    negated: bool = False


@dataclass(frozen=True)
class Seq:
    items: tuple[object, ...]


@dataclass(frozen=True)
class Alt:
    branches: tuple[object, ...]


@dataclass(frozen=True)
class Group:
    index: int  # 1-based capturing group index
    expr: object


@dataclass(frozen=True)
class Repeat:
    expr: object
    min_count: int
    max_count: int | None  # None means unbounded
    greedy: bool = True


_DIGIT_RANGES: tuple[tuple[str, str], ...] = (("0", "9"),)
_WORD_RANGES: tuple[tuple[str, str], ...] = (
    ("0", "9"),
    ("A", "Z"),
    ("_", "_"),
    ("a", "z"),
)
_SPACE_RANGES: tuple[tuple[str, str], ...] = (
    ("\t", "\r"),
    (" ", " "),
)

_SIMPLE_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "f": "\f",
    "v": "\v",
}

_META_ESCAPES = set(r"\.^$*+?()[]{}|")


def _shorthand_class(ch: str) -> CharClass | None:
    if ch == "d":
        return CharClass(_DIGIT_RANGES, False)
    if ch == "D":
        return CharClass(_DIGIT_RANGES, True)
    if ch == "w":
        return CharClass(_WORD_RANGES, False)
    if ch == "W":
        return CharClass(_WORD_RANGES, True)
    if ch == "s":
        return CharClass(_SPACE_RANGES, False)
    if ch == "S":
        return CharClass(_SPACE_RANGES, True)
    return None


def _expand_shorthand_ranges(ch: str) -> list[tuple[str, str]] | None:
    if ch == "d":
        return list(_DIGIT_RANGES)
    if ch == "w":
        return list(_WORD_RANGES)
    if ch == "s":
        return list(_SPACE_RANGES)
    if ch in ("D", "W", "S"):
        base = _expand_shorthand_ranges(ch.lower())
        assert base is not None
        return _complement_ranges(base)
    return None


def _merge_ranges(ranges: list[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    if not ranges:
        return ()
    pts = sorted((ord(a), ord(b)) for a, b in ranges)
    merged: list[list[int]] = [[pts[0][0], pts[0][1]]]
    for lo, hi in pts[1:]:
        if lo <= merged[-1][1] + 1:
            if hi > merged[-1][1]:
                merged[-1][1] = hi
        else:
            merged.append([lo, hi])
    return tuple((chr(lo), chr(hi)) for lo, hi in merged)


def _complement_ranges(ranges: list[tuple[str, str]]) -> list[tuple[str, str]]:
    merged = _merge_ranges(ranges)
    out: list[tuple[str, str]] = []
    cur = 0
    max_cp = 0x10FFFF
    for a, b in merged:
        lo, hi = ord(a), ord(b)
        if cur < lo:
            out.append((chr(cur), chr(lo - 1)))
        cur = hi + 1
    if cur <= max_cp:
        out.append((chr(cur), chr(max_cp)))
    return out


class _Parser:
    def __init__(self, pattern: str) -> None:
        self.pattern = pattern
        self.n = len(pattern)
        self.pos = 0
        self.groups = 0

    def peek(self) -> str | None:
        if self.pos < self.n:
            return self.pattern[self.pos]
        return None

    def consume(self) -> str:
        ch = self.pattern[self.pos]
        self.pos += 1
        return ch

    def parse(self) -> tuple[object, int]:
        node = self._parse_alt()
        if self.pos != self.n:
            raise RegexError(f"Unexpected character {self.pattern[self.pos]!r} at position {self.pos}")
        return node, self.groups

    def _parse_alt(self) -> object:
        branches = [self._parse_seq()]
        while self.peek() == "|":
            self.consume()
            branches.append(self._parse_seq())
        if len(branches) == 1:
            return branches[0]
        return Alt(tuple(branches))

    def _parse_seq(self) -> object:
        items: list[object] = []
        while True:
            ch = self.peek()
            if ch is None or ch in ("|", ")"):
                break
            items.append(self._parse_repeat())
        if not items:
            return Empty()
        if len(items) == 1:
            return items[0]
        return Seq(tuple(items))

    def _parse_repeat(self) -> object:
        atom = self._parse_atom()
        ch = self.peek()
        if ch in ("*", "+", "?", "{"):
            if isinstance(atom, Anchor):
                raise RegexError(f"Cannot apply quantifier {ch!r} to anchor at position {self.pos}")
            min_c, max_c = self._parse_quantifier()
            greedy = True
            if self.peek() == "?":
                self.consume()
                greedy = False
            nxt = self.peek()
            if nxt in ("*", "+", "?", "{"):
                raise RegexError(f"Multiple repeat quantifier {nxt!r} at position {self.pos}")
            return Repeat(atom, min_c, max_c, greedy)
        return atom

    def _parse_quantifier(self) -> tuple[int, int | None]:
        ch = self.consume()
        if ch == "*":
            return 0, None
        if ch == "+":
            return 1, None
        if ch == "?":
            return 0, 1
        start = self.pos
        while self.pos < self.n and self.pattern[self.pos].isdigit():
            self.pos += 1
        if self.pos == start:
            raise RegexError(f"Invalid quantifier at position {start - 1}")
        min_c = int(self.pattern[start : self.pos])
        if self.peek() == "}":
            self.consume()
            return min_c, min_c
        if self.peek() != ",":
            raise RegexError(f"Expected ',' or '}}' in quantifier at position {self.pos}")
        self.consume()
        if self.peek() == "}":
            self.consume()
            return min_c, None
        hi_start = self.pos
        while self.pos < self.n and self.pattern[self.pos].isdigit():
            self.pos += 1
        if self.pos == hi_start or self.peek() != "}":
            raise RegexError(f"Invalid upper bound in quantifier at position {self.pos}")
        max_c = int(self.pattern[hi_start : self.pos])
        self.consume()
        if max_c < min_c:
            raise RegexError(f"Quantifier bounds out of order: {{{min_c},{max_c}}}")
        return min_c, max_c

    def _parse_atom(self) -> object:
        ch = self.peek()
        if ch is None:
            raise RegexError("Unexpected end of pattern")
        if ch in ("*", "+", "?", "{"):
            raise RegexError(f"Nothing to repeat at position {self.pos}")
        if ch == ")":
            raise RegexError(f"Unbalanced ')' at position {self.pos}")
        if ch == ".":
            self.consume()
            return Dot()
        if ch in ("^", "$"):
            self.consume()
            return Anchor(ch)
        if ch == "(":
            self.consume()
            if self.peek() == "?":
                self.consume()
                if self.peek() != ":":
                    raise RegexError(f"Unsupported group extension at position {self.pos}")
                self.consume()
                expr = self._parse_alt()
                if self.peek() != ")":
                    raise RegexError("Unclosed '(?:' group")
                self.consume()
                return expr
            self.groups += 1
            idx = self.groups
            expr = self._parse_alt()
            if self.peek() != ")":
                raise RegexError("Unclosed '(' group")
            self.consume()
            return Group(idx, expr)
        if ch == "[":
            return self._parse_char_class()
        if ch == "\\":
            return self._parse_escape()
        self.consume()
        return Literal(ch)

    def _parse_escape(self) -> object:
        self.consume()  # '\'
        ch = self.peek()
        if ch is None:
            raise RegexError("Trailing backslash at end of pattern")
        self.consume()
        cls = _shorthand_class(ch)
        if cls is not None:
            return cls
        if ch in _SIMPLE_ESCAPES:
            return Literal(_SIMPLE_ESCAPES[ch])
        if ch in _META_ESCAPES:
            return Literal(ch)
        if ch.isalpha() or ch.isdigit():
            raise RegexError(f"Unsupported escape \\{ch}")
        return Literal(ch)

    def _parse_class_atom(self) -> tuple[str | None, list[tuple[str, str]] | None]:
        ch = self.consume()
        if ch == "\\":
            esc = self.peek()
            if esc is None:
                raise RegexError("Trailing backslash inside character class")
            self.consume()
            sh = _expand_shorthand_ranges(esc)
            if sh is not None:
                return None, sh
            if esc in _SIMPLE_ESCAPES:
                return _SIMPLE_ESCAPES[esc], None
            if esc in _META_ESCAPES or esc in ("-", "^", "]"):
                return esc, None
            if esc.isalpha() or esc.isdigit():
                raise RegexError(f"Unsupported escape \\{esc} in character class")
            return esc, None
        return ch, None

    def _parse_char_class(self) -> CharClass:
        self.consume()  # '['
        if self.pos >= self.n:
            raise RegexError("Unclosed '[' character class")
        negated = False
        if self.peek() == "^":
            negated = True
            self.consume()
        ranges: list[tuple[str, str]] = []
        first = True
        while True:
            if self.pos >= self.n:
                raise RegexError("Unclosed '[' character class")
            if self.peek() == "]" and not first:
                self.consume()
                break
            first = False
            ch, sh = self._parse_class_atom()
            if sh is not None:
                ranges.extend(sh)
                continue
            assert ch is not None
            if self.peek() == "-" and self.pos + 1 < self.n and self.pattern[self.pos + 1] != "]":
                self.consume()  # '-'
                end_ch, end_sh = self._parse_class_atom()
                if end_sh is not None:
                    ranges.append((ch, ch))
                    ranges.append(("-", "-"))
                    ranges.extend(end_sh)
                    continue
                assert end_ch is not None
                if ord(ch) > ord(end_ch):
                    raise RegexError(f"Bad character range {ch}-{end_ch}")
                ranges.append((ch, end_ch))
            else:
                ranges.append((ch, ch))
        if not ranges:
            raise RegexError("Empty character class")
        return CharClass(_merge_ranges(ranges), negated)


def parse(pattern: str) -> tuple[object, int]:
    """Parse a regex pattern and return (ast, num_capturing_groups)."""
    return _Parser(pattern).parse()
EOF

cat <<'EOF' > re_linear/compiler.py
"""Bytecode compiler for the linear-time Pike VM."""

from __future__ import annotations

from dataclasses import dataclass

from .parser import Anchor, Alt, CharClass, Dot, Empty, Group, Literal, Repeat, Seq

# Opcode constants
OP_CHAR = 0         # (OP_CHAR, char_code)
OP_DOT = 1          # (OP_DOT,)  -- matches anything except '\n'
OP_CLASS = 2        # (OP_CLASS, ascii_mask, non_ascii_ranges, negated)
OP_ANCHOR_START = 3 # (OP_ANCHOR_START,)
OP_ANCHOR_END = 4   # (OP_ANCHOR_END,)
OP_SAVE = 5         # (OP_SAVE, slot_index)
OP_JMP = 6          # (OP_JMP, target_pc)
OP_SPLIT = 7        # (OP_SPLIT, first_pc, second_pc)
OP_BEGIN_ITER = 8   # (OP_BEGIN_ITER, depth)
OP_END_ITER = 9     # (OP_END_ITER, depth, nonempty_pc, empty_pc)
OP_MATCH = 10       # (OP_MATCH,)


@dataclass(frozen=True)
class Program:
    instructions: tuple[tuple[int, ...], ...]
    num_groups: int
    max_nullable_depth: int  # 0 means no nullable-loop tracking needed
    anchored_start: bool     # True iff every match must start at index 0


def _is_nullable(node: object) -> bool:
    if isinstance(node, Empty):
        return True
    if isinstance(node, Anchor):
        return True
    if isinstance(node, (Literal, Dot, CharClass)):
        return False
    if isinstance(node, Seq):
        return all(_is_nullable(it) for it in node.items)
    if isinstance(node, Alt):
        return any(_is_nullable(b) for b in node.branches)
    if isinstance(node, Group):
        return _is_nullable(node.expr)
    if isinstance(node, Repeat):
        return node.min_count == 0 or _is_nullable(node.expr)
    raise TypeError(f"Unknown AST node: {node!r}")


def _starts_with_caret(node: object) -> bool:
    if isinstance(node, Anchor):
        return node.kind == "^"
    if isinstance(node, Group):
        return _starts_with_caret(node.expr)
    if isinstance(node, Seq):
        for it in node.items:
            if _starts_with_caret(it):
                return True
            if not isinstance(it, Anchor):
                return False
        return False
    if isinstance(node, Alt):
        return bool(node.branches) and all(_starts_with_caret(b) for b in node.branches)
    return False


def _compile_class(cls: CharClass) -> tuple[int, tuple[tuple[int, int], ...], bool]:
    mask = 0
    non_ascii: list[tuple[int, int]] = []
    for a, b in cls.ranges:
        lo, hi = ord(a), ord(b)
        if lo < 128:
            ascii_hi = hi if hi < 128 else 127
            for code in range(lo, ascii_hi + 1):
                mask |= 1 << code
        if hi >= 128:
            non_ascii.append((lo if lo >= 128 else 128, hi))
    if cls.negated:
        mask = ((1 << 128) - 1) ^ mask
    return mask, tuple(non_ascii), cls.negated


class _Compiler:
    def __init__(self) -> None:
        self.code: list[list[int | object]] = []
        self.max_nullable_depth = 0

    def emit(self, *op: int | object) -> int:
        pc = len(self.code)
        self.code.append(list(op))
        return pc

    def cur(self) -> int:
        return len(self.code)

    def patch(self, pc: int, idx: int, target: int) -> None:
        self.code[pc][idx] = target

    def compile_node(self, node: object, nullable_depth: int) -> None:
        if isinstance(node, Empty):
            return
        if isinstance(node, Literal):
            self.emit(OP_CHAR, ord(node.char))
            return
        if isinstance(node, Dot):
            self.emit(OP_DOT)
            return
        if isinstance(node, CharClass):
            mask, non_ascii, negated = _compile_class(node)
            self.emit(OP_CLASS, mask, non_ascii, negated)
            return
        if isinstance(node, Anchor):
            self.emit(OP_ANCHOR_START if node.kind == "^" else OP_ANCHOR_END)
            return
        if isinstance(node, Seq):
            for it in node.items:
                self.compile_node(it, nullable_depth)
            return
        if isinstance(node, Group):
            self.emit(OP_SAVE, node.index * 2)
            self.compile_node(node.expr, nullable_depth)
            self.emit(OP_SAVE, node.index * 2 + 1)
            return
        if isinstance(node, Alt):
            branches = node.branches
            end_jmps: list[int] = []
            for i, branch in enumerate(branches):
                if i < len(branches) - 1:
                    split_pc = self.emit(OP_SPLIT, 0, 0)
                    self.patch(split_pc, 1, self.cur())
                    self.compile_node(branch, nullable_depth)
                    end_jmps.append(self.emit(OP_JMP, 0))
                    self.patch(split_pc, 2, self.cur())
                else:
                    self.compile_node(branch, nullable_depth)
            end_pc = self.cur()
            for j in end_jmps:
                self.patch(j, 1, end_pc)
            return
        if isinstance(node, Repeat):
            self._compile_repeat(node, nullable_depth)
            return
        raise TypeError(f"Unknown AST node: {node!r}")

    def _compile_repeat(self, node: Repeat, nullable_depth: int) -> None:
        expr = node.expr
        min_c = node.min_count
        max_c = node.max_count
        greedy = node.greedy
        nullable = _is_nullable(expr)

        # Unroll mandatory repetitions (no empty-iteration guard on these)
        for _ in range(min_c):
            self.compile_node(expr, nullable_depth)

        if max_c is None:
            # Unbounded tail: expr* or expr*?
            loop_pc = self.cur()
            split_pc = self.emit(OP_SPLIT, 0, 0)
            body_pc = self.cur()
            if nullable:
                depth = nullable_depth
                if depth + 1 > self.max_nullable_depth:
                    self.max_nullable_depth = depth + 1
                self.emit(OP_BEGIN_ITER, depth)
                self.compile_node(expr, depth + 1)
                end_iter_pc = self.emit(OP_END_ITER, depth, loop_pc, 0)
                exit_pc = self.cur()
                self.patch(end_iter_pc, 3, exit_pc)
            else:
                self.compile_node(expr, nullable_depth)
                self.emit(OP_JMP, loop_pc)
                exit_pc = self.cur()
            if greedy:
                self.patch(split_pc, 1, body_pc)
                self.patch(split_pc, 2, exit_pc)
            else:
                self.patch(split_pc, 1, exit_pc)
                self.patch(split_pc, 2, body_pc)
            return

        rem = max_c - min_c
        if rem <= 0:
            return

        # Bounded optional tail: up to `rem` more iterations
        end_iter_pcs: list[int] = []
        split_pcs: list[int] = []
        for _ in range(rem):
            split_pc = self.emit(OP_SPLIT, 0, 0)
            split_pcs.append(split_pc)
            body_pc = self.cur()
            if nullable:
                depth = nullable_depth
                if depth + 1 > self.max_nullable_depth:
                    self.max_nullable_depth = depth + 1
                self.emit(OP_BEGIN_ITER, depth)
                self.compile_node(expr, depth + 1)
                next_pc_placeholder = self.emit(OP_END_ITER, depth, 0, 0)
                self.patch(next_pc_placeholder, 2, self.cur())
                end_iter_pcs.append(next_pc_placeholder)
            else:
                self.compile_node(expr, nullable_depth)
            if greedy:
                self.patch(split_pc, 1, body_pc)
            else:
                self.patch(split_pc, 2, body_pc)
        exit_pc = self.cur()
        for sp in split_pcs:
            if greedy:
                self.patch(sp, 2, exit_pc)
            else:
                self.patch(sp, 1, exit_pc)
        for ep in end_iter_pcs:
            self.patch(ep, 3, exit_pc)


def compile_ast(ast: object, num_groups: int) -> Program:
    c = _Compiler()
    c.emit(OP_SAVE, 0)
    c.compile_node(ast, 0)
    c.emit(OP_SAVE, 1)
    c.emit(OP_MATCH)
    insts = tuple(tuple(op) for op in c.code)
    return Program(
        instructions=insts,
        num_groups=num_groups,
        max_nullable_depth=c.max_nullable_depth,
        anchored_start=_starts_with_caret(ast),
    )
EOF

cat <<'EOF' > re_linear/vm.py
"""Guaranteed linear-time Pike VM with Perl leftmost-first submatch captures."""

from __future__ import annotations

from typing import Any, Iterator

from .compiler import (
    OP_ANCHOR_END,
    OP_ANCHOR_START,
    OP_BEGIN_ITER,
    OP_CHAR,
    OP_CLASS,
    OP_DOT,
    OP_END_ITER,
    OP_JMP,
    OP_MATCH,
    OP_SAVE,
    OP_SPLIT,
    Program,
)


class Match:
    """Represents a successful regex match."""

    __slots__ = ("string", "pos", "endpos", "_slots")

    def __init__(self, string: str, pos: int, endpos: int, slots: tuple[int, ...]) -> None:
        self.string = string
        self.pos = pos
        self.endpos = endpos
        self._slots = slots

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
        return tuple(
            default if (v := self._single_group(g)) is None else v
            for g in range(1, n + 1)
        )


def _match_non_ascii(code: int, ranges: tuple[tuple[int, int], ...], negated: bool) -> bool:
    for lo, hi in ranges:
        if lo <= code <= hi:
            return not negated
        if code < lo:
            break
    return negated


class Pattern:
    """Compiled linear-time regex pattern."""

    def __init__(self, pattern: str, num_groups: int, program: Program) -> None:
        self.pattern = pattern
        self.groups = num_groups
        self._program = program
        self._init_slots = (-1,) * (2 * (num_groups + 1))

    def _exec(self, text: str, pos: int, endpos: int, anchored: bool, full: bool) -> Match | None:
        n = len(text)
        if pos < 0:
            pos = 0
        elif pos > n:
            pos = n
        if endpos < pos:
            endpos = pos
        elif endpos > n:
            endpos = n

        prog = self._program
        insts = prog.instructions
        num_insts = len(insts)
        max_nd = prog.max_nullable_depth
        stride = max_nd + 1  # min_d in [0 .. max_nd]; max_nd represents INF
        inf_d = max_nd
        use_depth = max_nd > 0
        init_slots = self._init_slots
        has_groups = self.groups > 0
        no_new_after_start = anchored or prog.anchored_start

        if use_depth:
            visited = [0] * (num_insts * stride)
        else:
            visited = [0] * num_insts
        gen = 0

        # Active thread lists hold (pc, slots, min_d) when use_depth else (pc, slots)
        clist: list[Any] = []
        nlist: list[Any] = []
        best: tuple[int, ...] | None = None

        # Pre-bind locals for tight loop speed
        _OP_CHAR = OP_CHAR
        _OP_DOT = OP_DOT
        _OP_CLASS = OP_CLASS
        _OP_ANCHOR_START = OP_ANCHOR_START
        _OP_ANCHOR_END = OP_ANCHOR_END
        _OP_SAVE = OP_SAVE
        _OP_JMP = OP_JMP
        _OP_SPLIT = OP_SPLIT
        _OP_BEGIN_ITER = OP_BEGIN_ITER
        _OP_END_ITER = OP_END_ITER
        _OP_MATCH = OP_MATCH

        # Iterative epsilon closure stack
        stack: list[Any] = []

        for sp in range(pos, endpos + 1):
            gen += 1
            nlist.clear()

            # Inject a new starting thread if allowed and no match found yet
            if best is None and (sp == pos or not no_new_after_start):
                if not prog.anchored_start or sp == 0:
                    if use_depth:
                        clist.append((0, init_slots, inf_d))
                    else:
                        clist.append((0, init_slots))

            if not clist:
                if best is not None or no_new_after_start:
                    break
                continue

            ch_code = ord(text[sp]) if sp < endpos else -1
            is_start = sp == 0
            is_end = sp == endpos

            # Process threads in strict priority order (highest first)
            matched_here = False
            for thread in clist:
                if matched_here:
                    break
                stack.append(thread)
                while stack:
                    if use_depth:
                        pc, slots, min_d = stack.pop()
                        vidx = pc * stride + min_d
                        if visited[vidx] == gen:
                            continue
                        visited[vidx] = gen
                    else:
                        pc, slots = stack.pop()
                        if visited[pc] == gen:
                            continue
                        visited[pc] = gen

                    op = insts[pc]
                    opcode = op[0]

                    if opcode == _OP_CHAR:
                        if ch_code == op[1]:
                            if use_depth:
                                nlist.append((pc + 1, slots, inf_d))
                            else:
                                nlist.append((pc + 1, slots))
                    elif opcode == _OP_DOT:
                        if ch_code >= 0 and ch_code != 10:
                            if use_depth:
                                nlist.append((pc + 1, slots, inf_d))
                            else:
                                nlist.append((pc + 1, slots))
                    elif opcode == _OP_CLASS:
                        if ch_code >= 0:
                            if ch_code < 128:
                                ok = bool((op[1] >> ch_code) & 1)
                            else:
                                ok = _match_non_ascii(ch_code, op[2], op[3])
                            if ok:
                                if use_depth:
                                    nlist.append((pc + 1, slots, inf_d))
                                else:
                                    nlist.append((pc + 1, slots))
                    elif opcode == _OP_SAVE:
                        slot_i = op[1]
                        if has_groups or slot_i < 2:
                            lst = list(slots)
                            lst[slot_i] = sp
                            new_slots = tuple(lst)
                        else:
                            new_slots = slots
                        if use_depth:
                            stack.append((pc + 1, new_slots, min_d))
                        else:
                            stack.append((pc + 1, new_slots))
                    elif opcode == _OP_SPLIT:
                        if use_depth:
                            stack.append((op[2], slots, min_d))
                            stack.append((op[1], slots, min_d))
                        else:
                            stack.append((op[2], slots))
                            stack.append((op[1], slots))
                    elif opcode == _OP_JMP:
                        if use_depth:
                            stack.append((op[1], slots, min_d))
                        else:
                            stack.append((op[1], slots))
                    elif opcode == _OP_ANCHOR_START:
                        if is_start:
                            if use_depth:
                                stack.append((pc + 1, slots, min_d))
                            else:
                                stack.append((pc + 1, slots))
                    elif opcode == _OP_ANCHOR_END:
                        if is_end:
                            if use_depth:
                                stack.append((pc + 1, slots, min_d))
                            else:
                                stack.append((pc + 1, slots))
                    elif opcode == _OP_BEGIN_ITER:
                        d = op[1]
                        nd = d if d < min_d else min_d
                        stack.append((pc + 1, slots, nd))
                    elif opcode == _OP_END_ITER:
                        d = op[1]
                        if d >= min_d:
                            nd = min_d if min_d < d else inf_d
                            stack.append((op[3], slots, nd))
                        else:
                            stack.append((op[2], slots, min_d))
                    elif opcode == _OP_MATCH:
                        if not full or is_end:
                            best = slots
                            matched_here = True
                            stack.clear()
                            break

            clist, nlist = nlist, clist
            nlist.clear()

            if sp == endpos:
                break

        if best is None:
            return None
        return Match(text, pos, endpos, best)

    def search(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        ep = len(text) if endpos is None else endpos
        return self._exec(text, pos, ep, anchored=False, full=False)

    def match(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        ep = len(text) if endpos is None else endpos
        return self._exec(text, pos, ep, anchored=True, full=False)

    def fullmatch(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        ep = len(text) if endpos is None else endpos
        return self._exec(text, pos, ep, anchored=True, full=True)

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
EOF
