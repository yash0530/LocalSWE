# Incremental Content-Addressed Build Graph (`bgraph`)

Implement and harden the multi-file content-addressed incremental build engine in `bgraph/` so that incremental builds are sound, deterministic, safe against filesystem attacks and corruption, and produce outputs identical to a clean from-scratch build.

## Module Layout

- `bgraph/__init__.py` — public exports
- `bgraph/errors.py` — exception hierarchy (`BuildError`, `CycleError`, `SecurityError`, `MissingInputError`, `ActionFailedError`, `StoreCorruptionError`, `DepfileError`)
- `bgraph/digest.py` — deterministic Merkle digesting for bytes, mappings, and workspace paths (`hash_bytes`, `digest_path`, `digest_mapping`)
- `bgraph/store.py` — content-addressed object store and JSON state persistence (`ContentStore`)
- `bgraph/deps.py` — path validation, symlink resolution, Makefile-style depfile parsing, and topological sorting (`validate_rel_path`, `resolve_symlink_chain`, `parse_depfile`, `topo_sort`)
- `bgraph/executor.py` — build graph execution engine (`Target`, `BuildContext`, `ActionResult`, `BuildResult`, `BuildEngine`)

## Public API & Engineering Specification

### 1. Deterministic Merkle Digests (`bgraph/digest.py`)
- `hash_bytes(data: bytes, tag: bytes = b"B") -> str` returns a domain-separated SHA-256 hex digest.
- `digest_mapping(items: Mapping[str, str], tag: bytes = b"M") -> str` computes a canonical order-independent SHA-256 hex digest over sorted key-value pairs.
- `digest_path(root: Path, rel_path: str) -> str` computes a deterministic Merkle SHA-256 digest of a file, symlink, or directory tree relative to `root`:
  - Must be **independent of timestamps** (e.g., `mtime`, `atime`, `ctime`).
  - Must distinguish entry types (regular file vs symlink vs directory) with domain separation.
  - Must include normalized relative POSIX path and permission mode bits (`stat.S_IMODE(st.st_mode)`).
  - For directories, must recursively hash all entries in sorted order including **empty subdirectories**.
  - For symlinks, must validate that the target chain neither escapes `root` (`SecurityError`) nor cycles (`CycleError`), and must incorporate both the symlink target text and the resolved target's digest.
  - Missing files or dangling symlinks raise `MissingInputError`.

### 2. Path Safety, Depfiles & Graph Ordering (`bgraph/deps.py`)
- `validate_rel_path(root: Path, rel_path: str, *, allow_symlink_leaf: bool = True) -> tuple[str, Path]` ensures `rel_path` is a valid non-empty relative path containing no null bytes and resolving strictly within `root` (including across symlink components). Prefix collisions with sibling directories must be rejected with `SecurityError`.
- `resolve_symlink_chain(root: Path, path: Path) -> Path` follows symlink hops safely within `root`, raising `CycleError` on symlink loops and `SecurityError` on any escape outside `root`.
- `parse_depfile(text: str, *, root: Path | None = None) -> list[str]` parses Makefile-style depfiles (`target: dep1 dep2 ...`), handling `#` comments, `\` line continuations, `\ ` escaped spaces, `$$` literals, and multiple rules. Raises `DepfileError` on malformed rules. Returns a sorted deduplicated list of dependency paths. When `root` is provided, every dependency path is validated to remain within `root`.
- `topo_sort(targets, requested=None) -> list[str]` returns a deterministic topological ordering of the requested targets (or all targets when `requested` is `None`) and raises `BuildError` for missing dependencies or `CycleError` for dependency cycles.

### 3. Content-Addressed Store (`bgraph/store.py`)
- `ContentStore(root: Path)` stores blobs under `root / "objects" / digest[:2] / digest` (path returned by `blob_path(digest: str) -> Path`).
- `put(data: bytes) -> str` must be **atomic**: partial or truncated blobs must never appear at the canonical object path if a write, flush, or fsync fails, and temporary files must be cleaned up on error.
- `get(digest: str) -> bytes` must verify content integrity against `digest`, raising `FileNotFoundError` if missing and `StoreCorruptionError` if bytes do not match.
- `exists(digest: str) -> bool` returns `True` only when the object is present and passes integrity verification.
- `verify(digest: str) -> bool` returns `False` when missing or corrupted.
- `save_json(name: str, data: Any) -> None` persists JSON state atomically; `load_json(name: str, default: Any = None) -> Any` loads it safely.

### 4. Incremental Execution Engine (`bgraph/executor.py`)
- `BuildEngine(root: Path, cache_dir: Path | None = None)` exposes `.store`, `add_target(target)`, `remove_target(name)`, `set_targets(targets)`, and `build(targets=None, *, prune_orphans=True) -> BuildResult` (`actions`, `executed`, `cached`, `restored`, `pruned`) to execute a graph of `Target`s (default store directory: `root / ".bgraph"`).
- Reject duplicate target names, duplicate output ownership across targets, outputs that collide with their own target's declared inputs, and outputs that collide with declared inputs of targets that do not transitively depend on the producer (`BuildError`).
- An action's cache key must depend on:
  - Target name, `params`, `env`, and declared `outputs`.
  - Declared `inputs` Merkle digests.
  - Upstream dependency targets' **actual output digests** (so byte-identical upstream rebuilds avoid unnecessary downstream rebuilds).
  - Previously discovered `depfile` dependency digests (so changes, deletions, permission changes, or symlink retargets in discovered headers/includes invalidate the target even when declared inputs are unchanged).
- When a target rebuilds and writes a new `depfile`, the newly parsed dependency set replaces the previously recorded set.
- If a cached artifact's CAS blob is missing or corrupted during a build, the engine must never materialize corrupt bytes into the workspace; it must treat the entry as invalid and rebuild cleanly.
- When restoring or caching outputs, preserve executable/permission mode bits.
- **Stale-output pruning**:
  - When a target's declared `outputs` list shrinks, previously produced outputs no longer claimed by any target must be removed from disk upon successful build.
  - When `build(targets=None, prune_orphans=True)` runs and targets were previously built but removed from the graph, their orphaned outputs must be removed from disk.
- **Failed-action rollback**:
  - If an action raises an exception or fails to produce all declared outputs, no partial or stale output files for that target may remain on disk, the failing target's cached manifest must not be committed, and `ActionFailedError` must be raised.

## Verification

Run the smoke tests from the workspace root:

```bash
pytest tests/test_smoke.py
```

Hidden verification runs randomized mutation differential testing (comparing incremental outputs and rebuild behavior against clean from-scratch builds), symlink-cycle and escape checks, dynamic depfile cascades, failed-action rollback, and CAS atomicity/corruption tests.
