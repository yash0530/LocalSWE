"""SemVer 2.0.0 version representation and parser."""
from __future__ import annotations

import re
from dataclasses import dataclass

_SIMPLE_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)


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

    def _cmp_key(self) -> tuple:
        return (self.major, self.minor, self.patch, tuple(str(x) for x in self.prerelease), self.build)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._cmp_key() == other._cmp_key()

    def __hash__(self) -> int:
        return hash(self._cmp_key())

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._cmp_key() < other._cmp_key()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._cmp_key() <= other._cmp_key()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._cmp_key() > other._cmp_key()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._cmp_key() >= other._cmp_key()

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
    m = _SIMPLE_RE.match(raw)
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
            if ident.isdigit():
                parts.append(int(ident))
            else:
                parts.append(ident)
        pre = tuple(parts)
    build_raw = m.group("build")
    build = tuple(build_raw.split(".")) if build_raw is not None else ()
    return Version(major, minor, patch, pre, build)
