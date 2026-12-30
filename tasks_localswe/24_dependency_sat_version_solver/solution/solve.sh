#!/usr/bin/env bash
set -euo pipefail

WORK="${M5_WORKSPACE:-$(pwd)}"
cd "$WORK"

cat <<'EOF' > pkgsolve/semver.py
"""Strict SemVer 2.0.0 version representation, parser, and total ordering."""
from __future__ import annotations

import re
from dataclasses import dataclass

_SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def _compare_pre_ident(a: int | str, b: int | str) -> int:
    a_int = isinstance(a, int)
    b_int = isinstance(b, int)
    if a_int and b_int:
        return -1 if a < b else (1 if a > b else 0)
    if a_int != b_int:
        # Per SemVer 2.0.0 §11.4.3: numeric identifiers always have lower precedence.
        return -1 if a_int else 1
    return -1 if a < b else (1 if a > b else 0)  # type: ignore[operator]


def _compare_versions(a: Version, b: Version) -> int:
    core_a = (a.major, a.minor, a.patch)
    core_b = (b.major, b.minor, b.patch)
    if core_a != core_b:
        return -1 if core_a < core_b else 1
    pre_a = a.prerelease
    pre_b = b.prerelease
    if not pre_a and not pre_b:
        return 0
    if not pre_a:
        return 1
    if not pre_b:
        return -1
    for ia, ib in zip(pre_a, pre_b):
        c = _compare_pre_ident(ia, ib)
        if c != 0:
            return c
    if len(pre_a) == len(pre_b):
        return 0
    return -1 if len(pre_a) < len(pre_b) else 1


@dataclass(frozen=True)
class Version:
    major: int
    minor: int
    patch: int
    prerelease: tuple[int | str, ...] = ()
    build: tuple[str, ...] = ()

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    @property
    def triple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def without_build(self) -> Version:
        if not self.build:
            return self
        return Version(self.major, self.minor, self.patch, self.prerelease, ())

    def bump_major(self) -> Version:
        return Version(self.major + 1, 0, 0)

    def bump_minor(self) -> Version:
        return Version(self.major, self.minor + 1, 0)

    def bump_patch(self) -> Version:
        return Version(self.major, self.minor, self.patch + 1)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        # Build metadata is ignored in precedence and equality.
        return (
            self.major == other.major
            and self.minor == other.minor
            and self.patch == other.patch
            and self.prerelease == other.prerelease
        )

    def __hash__(self) -> int:
        # Build metadata is ignored in hashing so equal versions hash identically.
        return hash((self.major, self.minor, self.patch, self.prerelease))

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return _compare_versions(self, other) < 0

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return _compare_versions(self, other) <= 0

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return _compare_versions(self, other) > 0

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return _compare_versions(self, other) >= 0

    def __str__(self) -> str:
        s = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            s += "-" + ".".join(str(x) for x in self.prerelease)
        if self.build:
            s += "+" + ".".join(self.build)
        return s


def parse_version(raw: str) -> Version:
    if not isinstance(raw, str):
        raise TypeError("version must be a string")
    m = _SEMVER_RE.match(raw)
    if not m:
        raise ValueError(f"invalid SemVer version: {raw!r}")
    major = int(m.group("major"))
    minor = int(m.group("minor"))
    patch = int(m.group("patch"))
    pre_raw = m.group("pre")
    pre: tuple[int | str, ...] = ()
    if pre_raw is not None:
        parts: list[int | str] = []
        for ident in pre_raw.split("."):
            if ident.isascii() and ident.isdigit():
                parts.append(int(ident))
            else:
                parts.append(ident)
        pre = tuple(parts)
    build_raw = m.group("build")
    build = tuple(build_raw.split(".")) if build_raw is not None else ()
    return Version(major, minor, patch, pre, build)
EOF

cat <<'EOF' > pkgsolve/constraints.py
"""SemVer constraint parsing and canonical interval set algebra."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .semver import Version, parse_version


def _min_pre(major: int, minor: int, patch: int) -> Version:
    """Lowest possible SemVer 2.0.0 prerelease for (major, minor, patch)."""
    return Version(major, minor, patch, (0,))


def _upper_exclusive_release(v: Version) -> Version:
    """Normalize <X.Y.Z (non-prerelease) to <X.Y.Z-0 so prereleases of X.Y.Z are excluded."""
    vb = v.without_build()
    if vb.is_prerelease:
        return vb
    return _min_pre(vb.major, vb.minor, vb.patch)


@dataclass(frozen=True)
class VersionInterval:
    low: Version | None = None
    low_inc: bool = False
    high: Version | None = None
    high_inc: bool = False

    def __post_init__(self) -> None:
        if self.low is not None and self.low.build:
            object.__setattr__(self, "low", self.low.without_build())
        if self.high is not None and self.high.build:
            object.__setattr__(self, "high", self.high.without_build())

    def is_empty(self) -> bool:
        if self.low is None or self.high is None:
            return False
        if self.low > self.high:
            return True
        if self.low == self.high and not (self.low_inc and self.high_inc):
            return True
        return False

    def contains(self, v: Version) -> bool:
        vb = v.without_build()
        if self.low is not None:
            if vb < self.low or (vb == self.low and not self.low_inc):
                return False
        if self.high is not None:
            if vb > self.high or (vb == self.high and not self.high_inc):
                return False
        return True


def _low_key(iv: VersionInterval) -> tuple[int, Version | None, int]:
    if iv.low is None:
        return (0, None, 0)
    return (1, iv.low, 0 if iv.low_inc else 1)


def _canonicalize(intervals: list[VersionInterval]) -> tuple[VersionInterval, ...]:
    non_empty = [iv for iv in intervals if not iv.is_empty()]
    if not non_empty:
        return ()
    non_empty.sort(key=_low_key)
    merged: list[VersionInterval] = [non_empty[0]]
    for cur in non_empty[1:]:
        prev = merged[-1]
        if prev.high is None:
            continue
        can_merge = False
        if cur.low is None:
            can_merge = True
        elif prev.high > cur.low:
            can_merge = True
        elif prev.high == cur.low and (prev.high_inc or cur.low_inc):
            can_merge = True
        if can_merge:
            if cur.high is None:
                new_high, new_high_inc = None, False
            elif prev.high is None or cur.high > prev.high:
                new_high, new_high_inc = cur.high, cur.high_inc
            elif cur.high == prev.high:
                new_high, new_high_inc = prev.high, prev.high_inc or cur.high_inc
            else:
                new_high, new_high_inc = prev.high, prev.high_inc
            merged[-1] = VersionInterval(prev.low, prev.low_inc, new_high, new_high_inc)
        else:
            merged.append(cur)
    return tuple(merged)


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
    def __init__(
        self,
        intervals: tuple[VersionInterval, ...] | list[VersionInterval] = (),
        *,
        prerelease_triples: frozenset[tuple[int, int, int]] = frozenset(),
    ) -> None:
        self.intervals = _canonicalize(list(intervals))
        self.prerelease_triples = prerelease_triples

    @classmethod
    def any(cls) -> VersionRange:
        return cls((VersionInterval(None, False, None, False),))

    @classmethod
    def empty(cls) -> VersionRange:
        return cls(())

    @classmethod
    def exact(cls, v: Version) -> VersionRange:
        vb = v.without_build()
        triples = frozenset((vb.triple,)) if vb.is_prerelease else frozenset()
        return cls((VersionInterval(vb, True, vb, True),), prerelease_triples=triples)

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

    def allows_prerelease(self, v: Version) -> bool:
        return v.triple in self.prerelease_triples

    def intersect(self, other: VersionRange) -> VersionRange:
        out: list[VersionInterval] = []
        i = 0
        j = 0
        a_list = self.intervals
        b_list = other.intervals
        while i < len(a_list) and j < len(b_list):
            a = a_list[i]
            b = b_list[j]
            iv = _intersect_interval(a, b)
            if iv is not None:
                out.append(iv)
            if a.high is None:
                j += 1
            elif b.high is None:
                i += 1
            elif a.high < b.high or (a.high == b.high and not a.high_inc and b.high_inc):
                i += 1
            else:
                j += 1
        return VersionRange(
            out,
            prerelease_triples=self.prerelease_triples | other.prerelease_triples,
        )

    def union(self, other: VersionRange) -> VersionRange:
        return VersionRange(
            list(self.intervals) + list(other.intervals),
            prerelease_triples=self.prerelease_triples | other.prerelease_triples,
        )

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
                return VersionRange(out)
            cur_low = iv.high
            cur_low_inc = not iv.high_inc
        out.append(VersionInterval(cur_low, cur_low_inc, None, False))
        return VersionRange(out)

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

    def __hash__(self) -> int:
        return hash(self.intervals)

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
                    high_str = str(iv.high)
                    if not iv.high_inc and iv.high.prerelease == (0,):
                        high_str = f"{iv.high.major}.{iv.high.minor}.{iv.high.patch}"
                    segs.append(("<=" if iv.high_inc else "<") + high_str)
                parts.append(" ".join(segs))
        return " || ".join(parts)


_COMP_RE = re.compile(r"^(>=|<=|!=|==|=|>|<|\^|~)?(.+)$")
_PARTIAL_RE = re.compile(r"^(\d+)(?:\.(\d+|[*xX]))?(?:\.(\d+|[*xX]))?$")
_WILD_CHARS = {"*", "x", "X"}


def _parse_partial_tuple(raw: str) -> tuple[int | None, int | None, int | None, Version | None]:
    raw = raw.strip()
    if raw in ("*", "x", "X"):
        return (None, None, None, None)
    m = _PARTIAL_RE.match(raw)
    if m:
        maj = int(m.group(1))
        min_s, pat_s = m.group(2), m.group(3)
        mn = None if (min_s is None or min_s in _WILD_CHARS) else int(min_s)
        pt = None if (pat_s is None or pat_s in _WILD_CHARS) else int(pat_s)
        if mn is None and pt is not None:
            raise ValueError(f"invalid partial version: {raw!r}")
        if mn is not None and pt is not None:
            return (maj, mn, pt, Version(maj, mn, pt))
        return (maj, mn, pt, None)
    v = parse_version(raw)
    return (v.major, v.minor, v.patch, v)


def _range_from_caret(body: str) -> VersionRange:
    maj, mn, pt, full = _parse_partial_tuple(body)
    if maj is None:
        return VersionRange.any()
    if full is not None:
        low = full.without_build()
        triples = frozenset((low.triple,)) if low.is_prerelease else frozenset()
        if low.major > 0:
            high = _min_pre(low.major + 1, 0, 0)
        elif low.minor > 0:
            high = _min_pre(0, low.minor + 1, 0)
        else:
            high = _min_pre(0, 0, low.patch + 1)
        return VersionRange((VersionInterval(low, True, high, False),), prerelease_triples=triples)
    if mn is None:
        return VersionRange((VersionInterval(Version(maj, 0, 0), True, _min_pre(maj + 1, 0, 0), False),))
    # maj.mn
    low = Version(maj, mn, 0)
    if maj > 0:
        high = _min_pre(maj + 1, 0, 0)
    else:
        high = _min_pre(0, mn + 1, 0)
    return VersionRange((VersionInterval(low, True, high, False),))


def _range_from_tilde(body: str) -> VersionRange:
    maj, mn, pt, full = _parse_partial_tuple(body)
    if maj is None:
        return VersionRange.any()
    if full is not None:
        low = full.without_build()
        triples = frozenset((low.triple,)) if low.is_prerelease else frozenset()
        high = _min_pre(low.major, low.minor + 1, 0)
        return VersionRange((VersionInterval(low, True, high, False),), prerelease_triples=triples)
    if mn is None:
        return VersionRange((VersionInterval(Version(maj, 0, 0), True, _min_pre(maj + 1, 0, 0), False),))
    return VersionRange((VersionInterval(Version(maj, mn, 0), True, _min_pre(maj, mn + 1, 0), False),))


def _range_from_wildcard(maj: int | None, mn: int | None) -> VersionRange:
    if maj is None:
        return VersionRange.any()
    if mn is None:
        return VersionRange((VersionInterval(Version(maj, 0, 0), True, _min_pre(maj + 1, 0, 0), False),))
    return VersionRange((VersionInterval(Version(maj, mn, 0), True, _min_pre(maj, mn + 1, 0), False),))


def _parse_token(tok: str) -> VersionRange:
    tok = tok.strip()
    if tok in ("*", "", "any", "x", "X"):
        return VersionRange.any()
    m = _COMP_RE.match(tok)
    if not m:
        raise ValueError(f"invalid constraint token: {tok!r}")
    op, body = m.group(1), m.group(2).strip()
    if not body:
        raise ValueError(f"missing version in constraint token: {tok!r}")
    if op == "^":
        return _range_from_caret(body)
    if op == "~":
        return _range_from_tilde(body)
    maj, mn, pt, full = _parse_partial_tuple(body)
    if full is None:
        if op in (None, "=", "=="):
            return _range_from_wildcard(maj, mn)
        if op == "!=":
            return VersionRange.any().difference(_range_from_wildcard(maj, mn))
        if maj is None:
            return VersionRange.any()
        low = Version(maj, mn or 0, 0)
        high_next = _min_pre(maj + 1, 0, 0) if mn is None else _min_pre(maj, mn + 1, 0)
        if op == ">=":
            return VersionRange((VersionInterval(low, True, None, False),))
        if op == ">":
            return VersionRange((VersionInterval(high_next, True, None, False),))
        if op == "<=":
            return VersionRange((VersionInterval(None, False, high_next, False),))
        if op == "<":
            return VersionRange((VersionInterval(None, False, _min_pre(low.major, low.minor, 0), False),))
        raise ValueError(f"unsupported operator: {op!r}")

    v = full.without_build()
    triples = frozenset((v.triple,)) if v.is_prerelease else frozenset()
    if op in (None, "=", "=="):
        return VersionRange.exact(v)
    if op == "!=":
        return VersionRange.any().difference(VersionRange.exact(v))
    if op == ">=":
        return VersionRange((VersionInterval(v, True, None, False),), prerelease_triples=triples)
    if op == ">":
        return VersionRange((VersionInterval(v, False, None, False),), prerelease_triples=triples)
    if op == "<=":
        return VersionRange((VersionInterval(None, False, v, True),), prerelease_triples=triples)
    if op == "<":
        upper = _upper_exclusive_release(v)
        return VersionRange((VersionInterval(None, False, upper, False),), prerelease_triples=triples)
    raise ValueError(f"unsupported operator: {op!r}")


def _parse_hyphen(left: str, right: str) -> VersionRange:
    lmaj, lmn, lpt, lfull = _parse_partial_tuple(left)
    rmaj, rmn, rpt, rfull = _parse_partial_tuple(right)
    triples: set[tuple[int, int, int]] = set()
    if lfull is not None:
        low = lfull.without_build()
        if low.is_prerelease:
            triples.add(low.triple)
    elif lmaj is None:
        low = None
    else:
        low = Version(lmaj, lmn or 0, 0)

    if rfull is not None:
        high = rfull.without_build()
        high_inc = True
        if high.is_prerelease:
            triples.add(high.triple)
    elif rmaj is None:
        high = None
        high_inc = False
    elif rmn is None:
        high = _min_pre(rmaj + 1, 0, 0)
        high_inc = False
    else:
        high = _min_pre(rmaj, rmn + 1, 0)
        high_inc = False
    return VersionRange(
        (VersionInterval(low, low is not None, high, high_inc),),
        prerelease_triples=frozenset(triples),
    )


def _split_and_tokens(segment: str) -> list[str]:
    # Normalize commas and whitespace between comparator tokens, keeping "op ver" together.
    raw = re.sub(r"\s*,\s*", " ", segment.strip())
    if not raw:
        return []
    # Merge standalone operators like ">= 1.0.0" into ">=1.0.0".
    raw = re.sub(r"(>=|<=|!=|==|=|>|<|\^|~)\s+", r"\1", raw)
    return raw.split()


def parse_constraint(spec: str) -> VersionRange:
    if not isinstance(spec, str):
        raise TypeError("constraint spec must be a string")
    spec = spec.strip()
    if spec in ("*", "", "any", "x", "X"):
        return VersionRange.any()
    result = VersionRange.empty()
    for or_part in spec.split("||"):
        part = or_part.strip()
        if not part:
            continue
        # Detect hyphen range: "<left> - <right>" (surrounded by whitespace so prerelease hyphens aren't matched).
        hm = re.match(r"^(\S+)\s+-\s+(\S+)$", part)
        if hm:
            result = result.union(_parse_hyphen(hm.group(1), hm.group(2)))
            continue
        tokens = _split_and_tokens(part)
        cur = VersionRange.any()
        for tok in tokens:
            cur = cur.intersect(_parse_token(tok))
        result = result.union(cur)
    return result
EOF

cat <<'EOF' > pkgsolve/registry.py
"""In-memory package registry with SemVer ordering and yanked-version metadata."""
from __future__ import annotations

from dataclasses import dataclass, field

from .constraints import VersionRange, parse_constraint
from .semver import Version, parse_version


@dataclass(frozen=True)
class PackageRelease:
    name: str
    version: Version
    dependencies: dict[str, VersionRange] = field(default_factory=dict)
    yanked: bool = False


class Registry:
    def __init__(self) -> None:
        self._packages: dict[str, dict[Version, PackageRelease]] = {}

    def add(
        self,
        name: str,
        version: str | Version,
        dependencies: dict[str, str | VersionRange] | None = None,
        *,
        yanked: bool = False,
    ) -> None:
        ver = (parse_version(version) if isinstance(version, str) else version).without_build()
        deps: dict[str, VersionRange] = {}
        for dep, spec in (dependencies or {}).items():
            deps[dep] = parse_constraint(spec) if isinstance(spec, str) else spec
        self._packages.setdefault(name, {})[ver] = PackageRelease(
            name=name,
            version=ver,
            dependencies=deps,
            yanked=yanked,
        )

    def has_package(self, name: str) -> bool:
        return name in self._packages

    def versions(
        self,
        name: str,
        *,
        include_yanked: bool = False,
        include_prereleases: bool = True,
    ) -> list[Version]:
        releases = self._packages.get(name)
        if not releases:
            return []
        out = [
            ver
            for ver, rel in releases.items()
            if (include_yanked or not rel.yanked)
            and (include_prereleases or not ver.is_prerelease)
        ]
        out.sort(reverse=True)
        return out

    def dependencies(self, name: str, version: Version) -> dict[str, VersionRange]:
        releases = self._packages.get(name, {})
        rel = releases.get(version.without_build())
        if rel is None:
            raise KeyError(f"unknown release {name}@{version}")
        return dict(rel.dependencies)

    def is_yanked(self, name: str, version: Version) -> bool:
        releases = self._packages.get(name, {})
        rel = releases.get(version.without_build())
        if rel is None:
            raise KeyError(f"unknown release {name}@{version}")
        return rel.yanked

    @classmethod
    def from_dict(cls, data: dict) -> Registry:
        reg = cls()
        for pkg, versions in data.items():
            for ver, meta in versions.items():
                if isinstance(meta, dict) and ("dependencies" in meta or "yanked" in meta):
                    reg.add(
                        pkg,
                        ver,
                        meta.get("dependencies", {}),
                        yanked=bool(meta.get("yanked", False)),
                    )
                else:
                    reg.add(pkg, ver, meta)
        return reg
EOF

cat <<'EOF' > pkgsolve/solver.py
"""PubGrub CDCL SemVer dependency solver with incompatibility learning & error reporting."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .constraints import VersionInterval, VersionRange, parse_constraint
from .registry import Registry
from .semver import Version

_ROOT_PACKAGE = "\x00__root__"
_ROOT_VERSION = Version(0, 0, 0)


class _Relation(Enum):
    SUBSET = 1
    DISJOINT = 2
    OVERLAPPING = 3


@dataclass(frozen=True)
class _Term:
    package: str
    constraint: VersionRange
    positive: bool = True

    def allowed(self) -> VersionRange:
        return self.constraint if self.positive else self.constraint.complement()

    def inverse(self) -> _Term:
        return _Term(self.package, self.constraint, not self.positive)

    def is_any(self) -> bool:
        return self.allowed().is_any()

    def relation(self, other: _Term) -> _Relation:
        """Relation of self relative to other (self ⊆ other, disjoint, overlapping)."""
        s = self.allowed()
        o = other.allowed()
        if s.is_subset_of(o):
            return _Relation.SUBSET
        if not s.intersects(o):
            return _Relation.DISJOINT
        return _Relation.OVERLAPPING

    def intersect(self, other: _Term) -> _Term:
        assert self.package == other.package
        if self.positive and other.positive:
            return _Term(self.package, self.constraint.intersect(other.constraint), True)
        if not self.positive and not other.positive:
            return _Term(self.package, self.constraint.union(other.constraint), False)
        pos, neg = (self, other) if self.positive else (other, self)
        return _Term(self.package, pos.constraint.difference(neg.constraint), True)

    def difference(self, other: _Term) -> _Term | None:
        """Return term representing self \\ other, or None if empty."""
        diff = self.allowed().difference(other.allowed())
        if diff.is_empty():
            return None
        return _Term(self.package, diff, True)

    def format_name(self) -> str:
        return "root" if self.package == _ROOT_PACKAGE else self.package

    def format(self, *, negate: bool = False) -> str:
        pkg = self.format_name()
        eff_pos = self.positive if not negate else not self.positive
        if self.package == _ROOT_PACKAGE:
            return "root"
        if eff_pos:
            if self.constraint.is_any():
                return f"any version of {pkg}"
            return f"{pkg} {self.constraint}"
        if self.constraint.is_any():
            return f"no version of {pkg}"
        return f"not {pkg} {self.constraint}"


@dataclass(frozen=True)
class _RootCause:
    pass


@dataclass(frozen=True)
class _DependencyCause:
    package: str
    pkg_range: VersionRange
    dep: str
    dep_range: VersionRange


@dataclass(frozen=True)
class _NoVersionsCause:
    package: str
    constraint: VersionRange


@dataclass(frozen=True)
class _ConflictCause:
    conflict: _Incompatibility
    other: _Incompatibility


_Cause = _RootCause | _DependencyCause | _NoVersionsCause | _ConflictCause


class _Incompatibility:
    def __init__(self, terms: list[_Term], cause: _Cause) -> None:
        merged: dict[str, _Term] = {}
        for t in terms:
            existing = merged.get(t.package)
            if existing is None:
                merged[t.package] = t
            else:
                merged[t.package] = existing.intersect(t)
        self.terms: tuple[_Term, ...] = tuple(merged.values())
        self.cause: _Cause = cause

    @property
    def is_failure(self) -> bool:
        if not self.terms:
            return True
        if len(self.terms) == 1 and self.terms[0].package == _ROOT_PACKAGE and self.terms[0].positive:
            return True
        return False

    def __repr__(self) -> str:
        return "Incompat(" + ", ".join(t.format() for t in self.terms) + ")"


@dataclass
class _Assignment:
    term: _Term
    decision_level: int
    index: int
    cause: _Incompatibility | None = None  # None for decisions


class _PartialSolution:
    def __init__(self) -> None:
        self._assignments: list[_Assignment] = []
        self._decisions: dict[str, Version] = {}
        self._positive: dict[str, _Term] = {}
        self._negative: dict[str, _Term] = {}
        self._prerelease_triples: dict[str, set[tuple[int, int, int]]] = {}
        self.decision_level: int = 0

    def _register_term(self, term: _Term) -> None:
        pkg = term.package
        if term.positive and term.constraint.prerelease_triples:
            self._prerelease_triples.setdefault(pkg, set()).update(
                term.constraint.prerelease_triples
            )
        old_pos = self._positive.get(pkg)
        if old_pos is not None:
            self._positive[pkg] = old_pos.intersect(term)
            return
        if term.positive:
            old_neg = self._negative.pop(pkg, None)
            self._positive[pkg] = term.intersect(old_neg) if old_neg is not None else term
        else:
            old_neg = self._negative.get(pkg)
            self._negative[pkg] = old_neg.intersect(term) if old_neg is not None else term

    def decide(self, package: str, version: Version) -> None:
        self.decision_level += 1
        term = _Term(package, VersionRange.exact(version), True)
        self._decisions[package] = version
        self._assignments.append(
            _Assignment(
                term=term,
                decision_level=self.decision_level,
                index=len(self._assignments),
                cause=None,
            )
        )
        self._register_term(term)

    def derive(self, term: _Term, cause: _Incompatibility) -> None:
        self._assignments.append(
            _Assignment(
                term=term,
                decision_level=self.decision_level,
                index=len(self._assignments),
                cause=cause,
            )
        )
        self._register_term(term)

    def backtrack(self, decision_level: int) -> None:
        self.decision_level = decision_level
        while self._assignments and self._assignments[-1].decision_level > decision_level:
            a = self._assignments.pop()
            if a.cause is None:
                self._decisions.pop(a.term.package, None)
        # Rebuild package summaries cleanly from remaining assignments.
        self._positive.clear()
        self._negative.clear()
        self._prerelease_triples.clear()
        for a in self._assignments:
            self._register_term(a.term)

    def current_term(self, package: str) -> _Term | None:
        t = self._positive.get(package)
        if t is not None:
            return t
        return self._negative.get(package)

    def relation(self, term: _Term) -> _Relation:
        cur = self.current_term(term.package)
        if cur is None:
            # An unassigned package may be absent or any version, so any term over it
            # (including `not pkg *`) is inconclusive until the package is constrained.
            return _Relation.OVERLAPPING
        return cur.relation(term)

    def satisfies(self, term: _Term) -> bool:
        return self.relation(term) == _Relation.SUBSET

    def satisfier(self, term: _Term) -> _Assignment:
        assigned: _Term | None = None
        for a in self._assignments:
            if a.term.package != term.package:
                continue
            assigned = a.term if assigned is None else assigned.intersect(a.term)
            if assigned.relation(term) == _Relation.SUBSET:
                return a
        raise RuntimeError(f"internal error: no satisfier for {term}")

    def undecided_positive(self) -> list[tuple[str, _Term]]:
        return [
            (pkg, term)
            for pkg, term in self._positive.items()
            if pkg not in self._decisions and pkg != _ROOT_PACKAGE
        ]

    def prerelease_triples(self, package: str) -> set[tuple[int, int, int]]:
        return self._prerelease_triples.get(package, set())

    @property
    def decisions(self) -> dict[str, Version]:
        return {k: v for k, v in self._decisions.items() if k != _ROOT_PACKAGE}


class _ErrorReporter:
    """Builds a human-readable PubGrub derivation tree for UNSAT conflicts."""

    def __init__(self, root_failure: _Incompatibility) -> None:
        self._root = root_failure
        self._derivations: dict[_Incompatibility, int] = {}
        self._lines: list[tuple[str, int | None]] = []
        self._count_derivations(root_failure)

    def _count_derivations(self, inc: _Incompatibility) -> None:
        self._derivations[inc] = self._derivations.get(inc, 0) + 1
        if self._derivations[inc] == 1 and isinstance(inc.cause, _ConflictCause):
            self._count_derivations(inc.cause.conflict)
            self._count_derivations(inc.cause.other)

    def _is_single_line(self, cause: _ConflictCause) -> bool:
        return (
            not isinstance(cause.conflict.cause, _ConflictCause)
            and not isinstance(cause.other.cause, _ConflictCause)
        )

    def _describe_external(self, inc: _Incompatibility) -> str:
        c = inc.cause
        if isinstance(c, _RootCause):
            return "root is required"
        if isinstance(c, _NoVersionsCause):
            pkg = "root" if c.package == _ROOT_PACKAGE else c.package
            return f"no versions of {pkg} match {c.constraint}"
        if isinstance(c, _DependencyCause):
            pkg = "root" if c.package == _ROOT_PACKAGE else f"{c.package} {c.pkg_range}"
            return f"{pkg} depends on {c.dep} {c.dep_range}"
        return ", ".join(t.format() for t in inc.terms)

    def _describe_conclusion(self, inc: _Incompatibility) -> str:
        if inc.is_failure:
            return "version solving failed"
        if len(inc.terms) == 1:
            return f"{inc.terms[0].format(negate=True)} is forbidden"
        return "cannot simultaneously satisfy " + " and ".join(t.format() for t in inc.terms)

    def _write(self, inc: _Incompatibility, prefix: str = "") -> None:
        if not isinstance(inc.cause, _ConflictCause):
            self._lines.append((f"{prefix}{self._describe_external(inc)}.", None))
            return
        c1, c2 = inc.cause.conflict, inc.cause.other
        if self._is_single_line(inc.cause):
            self._lines.append(
                (
                    f"{prefix}Because {self._describe_external(c1)} and "
                    f"{self._describe_external(c2)}, {self._describe_conclusion(inc)}.",
                    None,
                )
            )
            return
        if isinstance(c1.cause, _ConflictCause):
            self._write(c1, prefix + "  ")
            if isinstance(c2.cause, _ConflictCause):
                self._write(c2, prefix + "  ")
                self._lines.append(
                    (f"{prefix}Thus, {self._describe_conclusion(inc)}.", None)
                )
            else:
                self._lines.append(
                    (
                        f"{prefix}And because {self._describe_external(c2)}, "
                        f"{self._describe_conclusion(inc)}.",
                        None,
                    )
                )
        else:
            self._write(c2, prefix + "  ")
            self._lines.append(
                (
                    f"{prefix}And because {self._describe_external(c1)}, "
                    f"{self._describe_conclusion(inc)}.",
                    None,
                )
            )

    def report(self) -> str:
        self._write(self._root)
        return "\n".join(line for line, _ in self._lines)


@dataclass
class SolverStats:
    decisions: int = 0
    conflicts: int = 0
    propagations: int = 0
    backjumps: int = 0
    learned_incompatibilities: int = 0


class ResolutionError(Exception):
    def __init__(self, explanation: str, incompatibility: _Incompatibility | None = None) -> None:
        self.explanation = explanation
        self.incompatibility = incompatibility
        super().__init__(explanation)


class Resolver:
    def __init__(
        self,
        registry: Registry,
        *,
        allow_prereleases: bool = False,
        allow_yanked: bool = False,
    ) -> None:
        self.registry = registry
        self.allow_prereleases = allow_prereleases
        self.allow_yanked = allow_yanked
        self.stats = SolverStats()
        self._incompats: dict[str, list[_Incompatibility]] = {}
        self._partial = _PartialSolution()
        self._added_dep_incompats: set[tuple[str, Version]] = set()
        self._root_deps: dict[str, VersionRange] = {}
        self._all_versions_cache: dict[str, list[Version]] = {}

    def _all_versions(self, pkg: str) -> list[Version]:
        cached = self._all_versions_cache.get(pkg)
        if cached is None:
            cached = self.registry.versions(pkg, include_yanked=True, include_prereleases=True)
            self._all_versions_cache[pkg] = cached
        return cached

    def _add_incompatibility(self, inc: _Incompatibility, *, learned: bool = False) -> None:
        if learned:
            self.stats.learned_incompatibilities += 1
        seen: set[str] = set()
        for t in inc.terms:
            if t.package not in seen:
                seen.add(t.package)
                self._incompats.setdefault(t.package, []).append(inc)

    def _eligible_versions(self, pkg: str, pos_range: VersionRange) -> list[Version]:
        exact_pin = pos_range.exact_version()
        pre_triples = self._partial.prerelease_triples(pkg)
        out: list[Version] = []
        for v in self._all_versions(pkg):
            if not pos_range.contains(v):
                continue
            if not self.allow_yanked and self.registry.is_yanked(pkg, v) and exact_pin != v:
                continue
            if (
                not self.allow_prereleases
                and v.is_prerelease
                and exact_pin != v
                and v.triple not in pre_triples
            ):
                continue
            out.append(v)
        return out

    def _propagate_incompat(self, inc: _Incompatibility) -> str | _Incompatibility:
        inconclusive: _Term | None = None
        for t in inc.terms:
            rel = self._partial.relation(t)
            if rel == _Relation.DISJOINT:
                return "satisfied"
            if rel == _Relation.OVERLAPPING:
                if inconclusive is not None:
                    return "inconclusive"
                inconclusive = t
        if inconclusive is None:
            return inc
        self._partial.derive(inconclusive.inverse(), inc)
        self.stats.propagations += 1
        return inconclusive.package

    def _propagate(self, package: str) -> _Incompatibility | None:
        changed = [package]
        in_queue = {package}
        while changed:
            pkg = changed.pop()
            in_queue.discard(pkg)
            for inc in list(self._incompats.get(pkg, ())):
                res = self._propagate_incompat(inc)
                if isinstance(res, _Incompatibility):
                    conflict = self._resolve_conflict(res)
                    if conflict is not None:
                        return conflict
                    # Restart propagation from the learned incompatibility's packages.
                    changed.clear()
                    in_queue.clear()
                    for t in self._last_learned.terms:
                        if t.package not in in_queue:
                            changed.append(t.package)
                            in_queue.add(t.package)
                    break
                if res not in ("satisfied", "inconclusive") and res not in in_queue:
                    changed.append(res)
                    in_queue.add(res)
        return None

    def _resolve_conflict(self, incompatibility: _Incompatibility) -> _Incompatibility | None:
        new_inc = False
        while not incompatibility.is_failure:
            most_recent_term: _Term | None = None
            most_recent_satisfier: _Assignment | None = None
            difference: _Term | None = None
            previous_level = 0
            for t in incompatibility.terms:
                sat = self._partial.satisfier(t)
                if most_recent_satisfier is None or sat.index > most_recent_satisfier.index:
                    if most_recent_satisfier is not None:
                        previous_level = max(previous_level, most_recent_satisfier.decision_level)
                    most_recent_term = t
                    most_recent_satisfier = sat
                else:
                    previous_level = max(previous_level, sat.decision_level)

            assert most_recent_term is not None and most_recent_satisfier is not None
            if most_recent_satisfier.cause is None or previous_level < most_recent_satisfier.decision_level:
                self.stats.backjumps += 1
                self._partial.backtrack(previous_level)
                if new_inc:
                    self._add_incompatibility(incompatibility, learned=True)
                self._last_learned = incompatibility
                return None

            prior_diff = most_recent_satisfier.term.difference(most_recent_term)
            if prior_diff is not None:
                prior_sat = self._partial.satisfier(prior_diff.inverse())
                previous_level = max(previous_level, prior_sat.decision_level)

            new_terms: list[_Term] = []
            for t in incompatibility.terms:
                if t.package != most_recent_term.package:
                    new_terms.append(t)
            for t in most_recent_satisfier.cause.terms:
                if t.package != most_recent_term.package:
                    new_terms.append(t)
            if prior_diff is not None:
                new_terms.append(prior_diff.inverse())

            incompatibility = _Incompatibility(
                new_terms,
                _ConflictCause(incompatibility, most_recent_satisfier.cause),
            )
            new_inc = True
            self.stats.conflicts += 1

        self.stats.conflicts += 1
        return incompatibility

    def _dependency_range_group(self, pkg: str, version: Version, dep: str, req: VersionRange) -> VersionRange:
        versions = self._all_versions(pkg)
        try:
            idx = versions.index(version)
        except ValueError:
            return VersionRange.exact(version)
        # versions is sorted descending: newer at smaller indices, older at larger indices.
        hi_idx = idx
        while hi_idx > 0:
            v_newer = versions[hi_idx - 1]
            if self.registry.dependencies(pkg, v_newer).get(dep) == req:
                hi_idx -= 1
            else:
                break
        lo_idx = idx
        while lo_idx + 1 < len(versions):
            v_older = versions[lo_idx + 1]
            if self.registry.dependencies(pkg, v_older).get(dep) == req:
                lo_idx += 1
            else:
                break
        low = None if lo_idx == len(versions) - 1 else versions[lo_idx + 1]
        high = None if hi_idx == 0 else versions[hi_idx - 1]
        return VersionRange((VersionInterval(low, False, high, False),))

    def _choose_package_version(self) -> tuple[str, Version] | _Incompatibility | None:
        undecided = self._partial.undecided_positive()
        if not undecided:
            return None
        # MRV heuristic: choose package with fewest eligible matching versions.
        best_pkg = ""
        best_eligible: list[Version] | None = None
        best_range: VersionRange | None = None
        for pkg, pos_term in sorted(undecided, key=lambda kv: kv[0]):
            eligible = self._eligible_versions(pkg, pos_term.constraint)
            if not eligible:
                inc = _Incompatibility(
                    [_Term(pkg, pos_term.constraint, True)],
                    _NoVersionsCause(pkg, pos_term.constraint),
                )
                self._add_incompatibility(inc)
                return inc
            if best_eligible is None or len(eligible) < len(best_eligible):
                best_pkg = pkg
                best_eligible = eligible
                best_range = pos_term.constraint
        assert best_eligible is not None and best_range is not None
        version = best_eligible[0]  # highest SemVer eligible version
        return best_pkg, version

    def _add_dependencies_for(self, pkg: str, version: Version) -> tuple[str, bool]:
        key = (pkg, version)
        if key in self._added_dep_incompats:
            return pkg, False
        self._added_dep_incompats.add(key)
        deps = self._root_deps if pkg == _ROOT_PACKAGE else self.registry.dependencies(pkg, version)
        conflict_hit = False
        for dep, req in deps.items():
            if pkg == _ROOT_PACKAGE:
                pkg_range = VersionRange.exact(_ROOT_VERSION)
            else:
                pkg_range = self._dependency_range_group(pkg, version, dep, req)
            inc = _Incompatibility(
                [
                    _Term(pkg, pkg_range, True),
                    _Term(dep, req, False),
                ],
                _DependencyCause(pkg, pkg_range, dep, req),
            )
            self._add_incompatibility(inc)
            if all(self._partial.satisfies(t) for t in inc.terms):
                conflict_hit = True
        return pkg, conflict_hit

    def solve(self, requirements: dict[str, str | VersionRange]) -> dict[str, Version]:
        self.stats = SolverStats()
        self._incompats = {}
        self._partial = _PartialSolution()
        self._added_dep_incompats = set()
        self._all_versions_cache = {}
        self._last_learned = _Incompatibility([], _RootCause())
        self._root_deps = {
            name: (parse_constraint(spec) if isinstance(spec, str) else spec)
            for name, spec in requirements.items()
        }
        if not self._root_deps:
            return {}

        # Root must be selected.
        self._add_incompatibility(
            _Incompatibility(
                [_Term(_ROOT_PACKAGE, VersionRange.exact(_ROOT_VERSION), False)],
                _RootCause(),
            )
        )
        # Seed root dependencies.
        self._add_dependencies_for(_ROOT_PACKAGE, _ROOT_VERSION)

        next_pkg = _ROOT_PACKAGE
        while True:
            conflict = self._propagate(next_pkg)
            if conflict is not None:
                reporter = _ErrorReporter(conflict)
                raise ResolutionError(reporter.report(), incompatibility=conflict)
            choice = self._choose_package_version()
            if choice is None:
                return self._partial.decisions
            if isinstance(choice, _Incompatibility):
                conflict = self._resolve_conflict(choice)
                if conflict is not None:
                    reporter = _ErrorReporter(conflict)
                    raise ResolutionError(reporter.report(), incompatibility=conflict)
                next_pkg = (
                    self._last_learned.terms[0].package
                    if self._last_learned.terms
                    else _ROOT_PACKAGE
                )
                continue
            pkg, version = choice
            self._add_dependencies_for(pkg, version)
            self._partial.decide(pkg, version)
            self.stats.decisions += 1
            next_pkg = pkg


def solve(
    registry: Registry,
    requirements: dict[str, str | VersionRange],
    *,
    allow_prereleases: bool = False,
    allow_yanked: bool = False,
) -> dict[str, Version]:
    return Resolver(
        registry,
        allow_prereleases=allow_prereleases,
        allow_yanked=allow_yanked,
    ).solve(requirements)
EOF
