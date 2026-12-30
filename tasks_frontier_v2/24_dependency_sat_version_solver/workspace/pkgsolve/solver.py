"""Dependency solver."""
from __future__ import annotations

from dataclasses import dataclass

from .constraints import VersionRange, parse_constraint
from .registry import Registry
from .semver import Version


@dataclass
class SolverStats:
    decisions: int = 0
    conflicts: int = 0
    propagations: int = 0
    backjumps: int = 0
    learned_incompatibilities: int = 0


class ResolutionError(Exception):
    def __init__(self, explanation: str) -> None:
        self.explanation = explanation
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

    def solve(self, requirements: dict[str, str | VersionRange]) -> dict[str, Version]:
        self.stats = SolverStats()
        reqs = {
            name: (parse_constraint(spec) if isinstance(spec, str) else spec)
            for name, spec in requirements.items()
        }
        chosen: dict[str, Version] = {}
        active_reqs: dict[str, list[VersionRange]] = {k: [v] for k, v in reqs.items()}

        def backtrack() -> bool:
            pending = [p for p in active_reqs if p not in chosen]
            if not pending:
                return True
            pkg = pending[0]
            constraints = active_reqs[pkg]
            for ver in reversed(self.registry.versions(pkg)):
                if not all(c.contains(ver) for c in constraints):
                    continue
                self.stats.decisions += 1
                chosen[pkg] = ver
                added: list[tuple[str, VersionRange]] = []
                ok = True
                for dep, rng in self.registry.dependencies(pkg, ver).items():
                    if dep in chosen and not rng.contains(chosen[dep]):
                        ok = False
                        break
                    active_reqs.setdefault(dep, []).append(rng)
                    added.append((dep, rng))
                if ok and backtrack():
                    return True
                for dep, rng in added:
                    active_reqs[dep].pop()
                    if not active_reqs[dep]:
                        del active_reqs[dep]
                del chosen[pkg]
                self.stats.conflicts += 1
            return False

        if not backtrack():
            raise ResolutionError("no compatible version solution found")
        return chosen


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
