# Recursive 3-Way VCS Merge Engine

Implement the full recursive 3-way tree and file merge engine in `vcsmerge/`.

## Repository Layout

- `vcsmerge/__init__.py` — public exports
- `vcsmerge/diff.py` — line-level Myers diff and 3-way `diff3` text merge
- `vcsmerge/dag.py` — commit DAG, `Blob`, `Commit`, ancestry queries, and lowest common ancestor (merge-base) computation
- `vcsmerge/rename.py` — exact and similarity-based rename detection
- `vcsmerge/merge.py` — recursive 3-way tree and commit merge engine

## Smoke Tests

Run:

```bash
pytest tests/test_smoke.py
```

Do not modify `tests/test_smoke.py`.

## Engineering Specification

### 1. `vcsmerge/diff.py`

- `EditOp(tag: str, a_start: int, a_end: int, b_start: int, b_end: int)` where `tag` is `"equal"`, `"delete"`, `"insert"`, or `"replace"`.
- `myers_diff(a: list[str], b: list[str]) -> list[EditOp]`:
  Compute a minimal edit script (Myers O((N+M)D) or equivalent minimal-edit LCS diff) covering all elements of `a` and `b` in order.
- `TextMergeResult(content: str, has_conflict: bool, conflict_count: int)`.
- `merge_lines(base: str, ours: str, theirs: str, *, ours_label: str = "ours", base_label: str = "base", theirs_label: str = "theirs") -> TextMergeResult`:
  Perform a line-level 3-way merge using `diff3` conflict markers:
  ```text
  <<<<<<< <ours_label>
  <ours lines>
  ||||||| <base_label>
  <base lines>
  =======
  <theirs lines>
  >>>>>>> <theirs_label>
  ```
  Requirements:
  - Fast paths when `ours == theirs`, `ours == base`, or `theirs == base` return cleanly with exact content and trailing newline preservation.
  - Identical edits made by both sides to the same base region resolve cleanly without duplication or conflict.
  - Disjoint edits separated by unchanged context lines merge cleanly.
  - Conflicting edits (including conflicting insertions at the same position and adjacent edits without a common context line) emit exact `diff3` markers with the specified labels.
  - If a non-empty conflict section lacks a trailing newline, terminate it with `\n` so the following marker always starts at column 0.

### 2. `vcsmerge/dag.py`

- File mode constants: `MODE_REGULAR = "100644"`, `MODE_EXECUTABLE = "100755"`, `MODE_SYMLINK = "120000"`.
- `Blob(content: bytes, mode: str = MODE_REGULAR)` with property `is_binary -> bool` (`b"\x00" in self.content`).
- `Commit(id: str, parents: tuple[str, ...], tree: dict[str, Blob], message: str = "")`.
- `CommitDAG`:
  - `add_commit(commit: Commit) -> Commit` (rejects duplicate IDs and missing parent IDs with `ValueError`).
  - `get(commit_id: str) -> Commit` (raises `KeyError` if unknown).
  - `ancestors(commit_id: str, *, include_self: bool = True) -> set[str]`.
  - `is_ancestor(a: str, b: str) -> bool`.
  - `lowest_common_ancestors(a: str, b: str) -> list[str]` — sorted list of **all** maximal common ancestors (merge bases) of `a` and `b` (returns `[]` for disjoint histories).

### 3. `vcsmerge/rename.py`

- `similarity_score(a: bytes, b: bytes) -> float` in `[0.0, 1.0]`:
  - Returns `1.0` for identical byte sequences (including both empty).
  - Returns `0.0` when exactly one sequence is empty.
  - Returns high similarity for renamed files with minor edits and low similarity for unrelated content.
- `detect_renames(base_tree: dict[str, Blob], target_tree: dict[str, Blob], threshold: float = 0.5) -> dict[str, str]`:
  - Maps deleted `base_tree` paths to added `target_tree` paths in a 1-to-1 matching.
  - Exact content matches take precedence (preferring matching basenames on ties).
  - Remaining pairs are matched greedily by descending similarity score (`>= threshold`), with deterministic tie-breaking.
  - Supports arbitrary nested POSIX relative paths (e.g., `pkg/a/file.py` -> `pkg/b/sub/file.py`).

### 4. `vcsmerge/merge.py`

- `ConflictKind(str, Enum)`: `CONTENT`, `BINARY`, `MODE`, `MODIFY_DELETE`, `ADD_ADD`, `RENAME_RENAME`, `RENAME_DELETE`, `RENAME_ADD`, `DIRECTORY_FILE`.
- `Conflict(path: str, kind: ConflictKind, message: str, sides: dict[str, str] = ...)`.
- `MergeResult(tree: dict[str, Blob], conflicts: list[Conflict], renames_ours: dict[str, str] = ..., renames_theirs: dict[str, str] = ..., virtual_bases_used: int = 0, lcas: list[str] = ...)` with property `is_clean -> bool`.
- `merge_trees(base, ours, theirs, *, rename_threshold=0.5, ours_label="ours", base_label="base", theirs_label="theirs") -> MergeResult`:
  - Performs rename detection on both `base -> ours` and `base -> theirs`.
  - Handles rename + content/mode merge when one side renames and the other modifies, or both rename to the same path.
  - Reports `RENAME_RENAME` when both sides rename the same base file to different paths (retaining both destination paths in `tree`).
  - Reports `RENAME_DELETE` when one side renames and the other deletes (retaining the renamed file in `tree`).
  - Reports `RENAME_ADD` when one side renames to a path where the other side adds a different file (or both rename different base files to the same path).
  - Reports `MODIFY_DELETE` when one side modifies and the other deletes (retaining the modified file in `tree`).
  - Reports `ADD_ADD` when both sides add the same path with different content (merging text files with `diff3` markers against empty base `""`).
  - Handles binary conflicts (`BINARY`, never injecting text markers into binary bytes) and file mode / symlink conflicts (`MODE`). Independent content and mode changes on opposite sides merge cleanly.
  - Reports `DIRECTORY_FILE` when one side has a file at path `p` and the other has entries under `p/...`. The directory entries remain at `p/...` and the conflicting file is retained at `f"{p}~file"` so no path in `tree` is both a file and a directory prefix.
- `merge_commits(dag, ours_id, theirs_id, *, rename_threshold=0.5, ours_label="ours", base_label="base", theirs_label="theirs") -> MergeResult`:
  - Handles fast-forward merges (`ours` ancestor of `theirs` or vice versa) cleanly.
  - Uses empty tree `{}` when `ours` and `theirs` share no common ancestor.
  - When multiple lowest common ancestors exist (criss-cross DAGs), recursively constructs a virtual merge base by merging the LCAs (incrementing `virtual_bases_used`) and folds deterministically if more than two LCAs exist.
  - Pure stdlib only (no external dependencies).
