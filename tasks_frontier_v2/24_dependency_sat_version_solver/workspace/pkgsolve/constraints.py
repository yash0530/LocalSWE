"""SemVer constraint parsing and interval algebra."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .semver import Version, parse_version


@dataclass(frozen=True)
class VersionInterval:
    low: Version | None = None
    low_inc: bool = False
    high: Version | None = None
    high_inc: bool = False

    def is_empty(self) -> bool:
        if self.low is None or self.high is None:
            return False
        if self.low > self.high:
            return True
        if self.low == self.high and not (self.low_inc and self.high_inc):
            return True
        return False

    def contains(self, v: Version) -> bool:
        if self.low is not None:
            if v < self.low or (v == self.low and not self.low_inc):
                return False
        if self.high is not None:
            if v > self.high or (v == self.high and not self.high_inc):
                return False
        return True


def _intersect_interval(a: VersionInterval, b: VersionInterval) -> VersionInterval | None:
    if a.low is None:
        low, low_inc = b.low, b.low_inc
    elif b.low is None:
        low, low_inc = a.low, a.low_inc
    elif a.low > b.low:
        low, low_inc = a.low, a.low_inc
    elif b.low > a.low:
        low, low_inc = b.low, b.low_inc
    else:
        low, low_inc = a.low, a.low_inc and b.low_inc

    if a.high is None:
        high, high_inc = b.high, b.high_inc
    elif b.high is None:
        high, high_inc = a.high, a.high_inc
    elif a.high < b.high:
        high, high_inc = a.high, a.high_inc
    elif b.high < a.high:
        high, high_inc = b.high, b.high_inc
    else:
        high, high_inc = a.high, a.high_inc and b.high_inc

    iv = VersionInterval(low, low_inc, high, high_inc)
    return None if iv.is_empty() else iv


class VersionRange:
    def __init__(self, intervals: tuple[VersionInterval, ...] = ()) -> None:
        self.intervals = tuple(iv for iv in intervals if not iv.is_empty())

    @classmethod
    def any(cls) -> VersionRange:
        return cls((VersionInterval(None, False, None, False),))

    @classmethod
    def empty(cls) -> VersionRange:
        return cls(())

    @classmethod
    def exact(cls, v: Version) -> VersionRange:
        vb = v.without_build()
        return cls((VersionInterval(vb, True, vb, True),))

    def is_empty(self) -> bool:
        return len(self.intervals) == 0

    def is_any(self) -> bool:
        return (
            len(self.intervals) == 1
            and self.intervals[0].low is None
            and self.intervals[0].high is None
        )

    def exact_version(self) -> Version | None:
        if len(self.intervals) == 1:
            iv = self.intervals[0]
            if iv.low is not None and iv.low == iv.high and iv.low_inc and iv.high_inc:
                return iv.low
        return None

    def contains(self, v: Version) -> bool:
        return any(iv.contains(v) for iv in self.intervals)

    def intersect(self, other: VersionRange) -> VersionRange:
        out: list[VersionInterval] = []
        for a in self.intervals:
            for b in other.intervals:
                iv = _intersect_interval(a, b)
                if iv is not None:
                    out.append(iv)
        return VersionRange(tuple(out))

    def union(self, other: VersionRange) -> VersionRange:
        return VersionRange(self.intervals + other.intervals)

    def complement(self) -> VersionRange:
        if self.is_empty():
            return VersionRange.any()
        out: list[VersionInterval] = []
        cur_low: Version | None = None
        cur_low_inc = False
        for iv in self.intervals:
            if iv.low is not None:
                c = VersionInterval(cur_low, cur_low_inc, iv.low, not iv.low_inc)
                if not c.is_empty():
                    out.append(c)
            if iv.high is None:
                return VersionRange(tuple(out))
            cur_low = iv.high
            cur_low_inc = not iv.high_inc
        out.append(VersionInterval(cur_low, cur_low_inc, None, False))
        return VersionRange(tuple(out))

    def difference(self, other: VersionRange) -> VersionRange:
        return self.intersect(other.complement())

    def intersects(self, other: VersionRange) -> bool:
        return not self.intersect(other).is_empty()

    def is_subset_of(self, other: VersionRange) -> bool:
        return self.difference(other).is_empty()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, VersionRange):
            return NotImplemented
        return self.intervals == other.intervals

    def __repr__(self) -> str:
        return f"VersionRange({self!s})"

    def __str__(self) -> str:
        if self.is_empty():
            return "empty"
        if self.is_any():
            return "*"
        parts = []
        for iv in self.intervals:
            if iv.low is not None and iv.low == iv.high and iv.low_inc and iv.high_inc:
                parts.append(str(iv.low))
            else:
                segs = []
                if iv.low is not None:
                    segs.append((">=" if iv.low_inc else ">") + str(iv.low))
                if iv.high is not None:
                    segs.append(("<=" if iv.high_inc else "<") + str(iv.high))
                parts.append(" ".join(segs))
        return " || ".join(parts)


_COMP_RE = re.compile(r"^(>=|<=|!=|==|=|>|<|\^|~)?(.+)$")


def _parse_token(tok: str) -> VersionRange:
    tok = tok.strip()
    if tok in ("*", "", "any", "x", "X"):
        return VersionRange.any()
    m = _COMP_RE.match(tok)
    if not m:
        raise ValueError(f"invalid constraint token: {tok!r}")
    op, body = m.group(1) or "=", m.group(2).strip()
    v = parse_version(body)
    if op in ("=", "=="):
        return VersionRange.exact(v)
    if op == "!=":
        return VersionRange.any().difference(VersionRange.exact(v))
    if op == ">=":
        return VersionRange((VersionInterval(v, True, None, False),))
    if op == ">":
        return VersionRange((VersionInterval(v, False, None, False),))
    if op == "<=":
        return VersionRange((VersionInterval(None, False, v, True),))
    if op == "<":
        return VersionRange((VersionInterval(None, False, v, False),))
    if op == "^":
        return VersionRange((VersionInterval(v, True, v.bump_major(), False),))
    if op == "~":
        return VersionRange((VersionInterval(v, True, v.bump_minor(), False),))
    raise ValueError(f"unsupported operator: {op!r}")


def parse_constraint(spec: str) -> VersionRange:
    spec = spec.strip()
    if spec in ("*", "", "any"):
        return VersionRange.any()
    result = VersionRange.empty()
    for or_part in spec.split("||"):
        cur = VersionRange.any()
        for tok in or_part.strip().split():
            cur = cur.intersect(_parse_token(tok))
        result = result.union(cur)
    return result
