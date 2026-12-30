"""In-memory package registry."""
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
        ver = parse_version(version) if isinstance(version, str) else version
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
        return sorted(releases.keys())

    def dependencies(self, name: str, version: Version) -> dict[str, VersionRange]:
        releases = self._packages.get(name, {})
        rel = releases.get(version)
        if rel is None:
            raise KeyError(f"unknown release {name}@{version}")
        return dict(rel.dependencies)

    def is_yanked(self, name: str, version: Version) -> bool:
        releases = self._packages.get(name, {})
        rel = releases.get(version)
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
