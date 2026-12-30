"""Regex pattern parser producing an AST."""

from __future__ import annotations

from dataclasses import dataclass


class RegexError(ValueError):
    """Raised when a regular expression pattern is syntactically invalid."""


# AST node types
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
    """Return positive ranges for shorthand escapes usable inside [...]."""
    if ch == "d":
        return list(_DIGIT_RANGES)
    if ch == "w":
        return list(_WORD_RANGES)
    if ch == "s":
        return list(_SPACE_RANGES)
    # Negated shorthands inside classes are handled by complement ranges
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
            # Reject stacked quantifiers like a**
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
        # '{' bounded quantifier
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
        """Return (single_char, None) or (None, shorthand_ranges)."""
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
                    # Treat '-' literally followed by shorthand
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
