# Task: PubGrub / CDCL SemVer Dependency Solver

## Objective
Fix and upgrade the multi-file Python SemVer dependency resolver in `pkgsolve/` to implement strict SemVer 2.0.0 ordering, complete range algebra, yanked/prerelease handling, cyclic dependency resolution, conflict-driven backjumping with incompatibility learning (PubGrub), and clear human-readable conflict explanation trees for unsatisfiable graphs.

Pure Python >= 3.11 standard library only (`pytest` for tests).

## Repository Layout
- `pkgsolve/__init__.py` — public exports
- `pkgsolve/semver.py` — SemVer 2.0.0 parsing, validation, and total ordering
- `pkgsolve/constraints.py` — SemVer range parser and interval set algebra (`VersionRange`)
- `pkgsolve/registry.py` — in-memory package registry with yanked version support
- `pkgsolve/solver.py` — PubGrub resolver (`Resolver`, `solve`, `ResolutionError`)
- `tests/test_smoke.py` — smoke tests (**protected; do not modify**)

## Specification

### 1. SemVer 2.0.0 (`pkgsolve/semver.py`)
- `Version(major, minor, patch, prerelease=(), build=())` (frozen dataclass) and `parse_version(raw: str) -> Version`.
- Strict validation:
  - Reject leading `v`, whitespace, missing patch/minor, negative numbers, empty identifiers, or invalid characters (only `[0-9A-Za-z-]` allowed in prerelease/build identifiers).
  - Reject leading zeros in numeric `major`, `minor`, `patch`, and numeric prerelease identifiers (e.g. `01.0.0`, `1.0.0-01`).
- Ordering & equality (`<`, `<=`, `>`, `>=`, `==`, `hash`):
  - Build metadata is ignored in equality, ordering, and hashing.
  - Prerelease versions have lower precedence than the corresponding normal release (`1.0.0-rc.1 < 1.0.0`).
  - Prerelease identifiers compare left-to-right: numeric identifiers numerically (`alpha.2 < alpha.10`), alphanumeric lexically (ASCII), numeric always lower than non-numeric (`1.0.0-1 < 1.0.0-alpha`), and shorter prefix lower when all preceding identifiers match (`1.0.0-alpha < 1.0.0-alpha.1`).
- Methods/properties: `is_prerelease`, `without_build()`, `bump_major()`, `bump_minor()`, `bump_patch()`, canonical `__str__()`.

### 2. Version Constraints & Set Algebra (`pkgsolve/constraints.py`)
- `VersionRange` represents a canonical union of disjoint, sorted `VersionInterval`s supporting:
  - `contains(v)`, `intersect(other)`, `union(other)`, `difference(other)`, `complement()`, `is_empty()`, `is_any()`, `intersects(other)`, `is_subset_of(other)`, `exact_version() -> Version | None`.
- `parse_constraint(spec: str) -> VersionRange` must support:
  - Any: `*`, `""`, `any`, `x`, `X`
  - Wildcards: `1`, `1.*`, `1.x`, `1.2`, `1.2.*`, `1.2.x`
  - Exact: `1.2.3`, `=1.2.3`, `==1.2.3`, `1.2.3-alpha.1`
  - Comparators: `>=`, `<=`, `>`, `<`, `!=` (allowing optional whitespace between operator and version, e.g. `>= 1.0.0`)
  - Caret `^`: `^1.2.3` (`>=1.2.3 <2.0.0`), `^0.2.3` (`>=0.2.3 <0.3.0`), `^0.0.3` (`>=0.0.3 <0.0.4`), `^0.0.0` (`>=0.0.0 <0.0.1`), partial `^1.2`, `^0.2`, `^0`, and prerelease `^1.2.3-alpha.1`
  - Tilde `~`: `~1.2.3` (`>=1.2.3 <1.3.0`), `~1.2` (`>=1.2.0 <1.3.0`), `~1` (`>=1.0.0 <2.0.0`), `~0.2.3`, and prerelease `~1.2.3-alpha.1`
  - Hyphen ranges: `1.2.3 - 2.3.4` (`>=1.2.3 <=2.3.4`), `1.2 - 2.3` (`>=1.2.0 <2.4.0`), `1 - 2` (`>=1.0.0 <3.0.0`)
  - Conjunctions (space or comma): `>=1.0.0 <2.0.0`, `>=1.0.0, <2.0.0`
  - Disjunctions: `^1.0.0 || ^2.0.0`
- Prerelease upper-bound normalization: exclusive release upper bounds `<X.Y.Z` (where `X.Y.Z` has no prerelease) exclude prereleases of `X.Y.Z` (i.e. normalized to `<X.Y.Z-0`).

### 3. Registry (`pkgsolve/registry.py`)
- `Registry`:
  - `add(name, version, dependencies=None, *, yanked=False)`
  - `versions(name, *, include_yanked=False, include_prereleases=True) -> list[Version]` (descending SemVer order, newest first)
  - `dependencies(name, version) -> dict[str, VersionRange]`
  - `is_yanked(name, version) -> bool`, `has_package(name) -> bool`, `from_dict(data)`

### 4. PubGrub Resolver (`pkgsolve/solver.py`)
- `solve(registry, requirements, *, allow_prereleases=False, allow_yanked=False) -> dict[str, Version]`
- `Resolver(registry, *, allow_prereleases=False, allow_yanked=False)` with `.solve(requirements)` and `.stats` (`decisions`, `conflicts`, `propagations`, `backjumps`, `learned_incompatibilities`).
- Resolution rules:
  - Always prefer highest compatible version when selecting among eligible candidates.
  - Yanked versions are skipped unless `allow_yanked=True` or explicitly pinned by an active exact equality constraint (`=X.Y.Z` or `==X.Y.Z`).
  - Prerelease versions are skipped unless `allow_prereleases=True` or an active constraint explicitly targets a prerelease on that same `(major, minor, patch)`.
  - Cyclic dependencies (including self-dependencies) are valid when mutually satisfiable and UNSAT when mutually contradictory.
  - Must implement incompatibility learning and conflict-driven backjumping so graphs with many independent choices before a deep conflict solve quickly (sub-second) without exponential backtracking.
  - On UNSAT, raise `ResolutionError` with a multi-line human-readable `.explanation` (also included in `str(err)`) naming the conflicting packages, constraints, and derivation chain.

## Verification
Run the smoke tests with:
```bash
pytest tests/test_smoke.py
```
Do not modify `tests/test_smoke.py`.
