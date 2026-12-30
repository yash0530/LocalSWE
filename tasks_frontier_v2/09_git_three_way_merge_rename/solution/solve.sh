#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > vcsmerge/dag.py
from __future__ import annotations

from dataclasses import dataclass

MODE_REGULAR = "100644"
MODE_EXECUTABLE = "100755"
MODE_SYMLINK = "120000"


@dataclass(frozen=True)
class Blob:
    content: bytes
    mode: str = MODE_REGULAR

    @property
    def is_binary(self) -> bool:
        return b"\x00" in self.content


@dataclass(frozen=True)
class Commit:
    id: str
    parents: tuple[str, ...]
    tree: dict[str, Blob]
    message: str = ""


class CommitDAG:
    """In-memory commit DAG supporting ancestry and all-LCA merge-base queries."""

    def __init__(self) -> None:
        self._commits: dict[str, Commit] = {}
        self._anc_cache: dict[str, frozenset[str]] = {}

    def add_commit(self, commit: Commit) -> Commit:
        if commit.id in self._commits:
            raise ValueError(f"Duplicate commit id: {commit.id}")
        for pid in commit.parents:
            if pid not in self._commits:
                raise ValueError(f"Missing parent commit: {pid}")
        self._commits[commit.id] = commit
        self._anc_cache.pop(commit.id, None)
        return commit

    def clone(self) -> CommitDAG:
        copy = CommitDAG()
        copy._commits = dict(self._commits)
        copy._anc_cache = dict(self._anc_cache)
        return copy

    def get(self, commit_id: str) -> Commit:
        return self._commits[commit_id]

    def _ancestors_frozen(self, commit_id: str) -> frozenset[str]:
        if commit_id not in self._commits:
            raise KeyError(commit_id)
        cached = self._anc_cache.get(commit_id)
        if cached is not None:
            return cached
        seen: set[str] = set()
        stack = [commit_id]
        while stack:
            cid = stack.pop()
            if cid in seen:
                continue
            seen.add(cid)
            sub = self._anc_cache.get(cid)
            if sub is not None:
                seen.update(sub)
                continue
            stack.extend(self._commits[cid].parents)
        result = frozenset(seen)
        self._anc_cache[commit_id] = result
        return result

    def ancestors(self, commit_id: str, *, include_self: bool = True) -> set[str]:
        anc = set(self._ancestors_frozen(commit_id))
        if not include_self:
            anc.discard(commit_id)
        return anc

    def is_ancestor(self, a: str, b: str) -> bool:
        if a not in self._commits:
            raise KeyError(a)
        return a in self._ancestors_frozen(b)

    def lowest_common_ancestors(self, a: str, b: str) -> list[str]:
        """Return sorted list of all maximal common ancestors (merge bases)."""
        common = self._ancestors_frozen(a) & self._ancestors_frozen(b)
        if not common:
            return []
        non_maximal: set[str] = set()
        for cid in common:
            # Strict ancestors of cid cannot be maximal common ancestors.
            anc = self._ancestors_frozen(cid)
            for other in common:
                if other != cid and other in anc:
                    non_maximal.add(other)
        return sorted(common - non_maximal)
EOF

cat <<'EOF' > vcsmerge/diff.py
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EditOp:
    tag: str  # "equal" | "delete" | "insert" | "replace"
    a_start: int
    a_end: int
    b_start: int
    b_end: int


@dataclass(frozen=True)
class TextMergeResult:
    content: str
    has_conflict: bool
    conflict_count: int


def _myers_raw_edits(a: list[str], b: list[str]) -> list[tuple[str, int, int]]:
    """Return sequence of atomic ('equal'|'delete'|'insert', ai, bi) steps via Myers O((N+M)D)."""
    n = len(a)
    m = len(b)
    if n == 0:
        return [("insert", 0, j) for j in range(m)]
    if m == 0:
        return [("delete", i, 0) for i in range(n)]

    max_d = n + m
    v: dict[int, int] = {1: 0}
    trace: list[dict[int, int]] = []

    found_d = 0
    for d in range(max_d + 1):
        trace.append(dict(v))
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v.get(k - 1, -1) < v.get(k + 1, -1)):
                x = v[k + 1]
            else:
                x = v[k - 1] + 1
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[k] = x
            if x >= n and y >= m:
                found_d = d
                break
        else:
            continue
        break

    # Backtrack from (n, m) to (0, 0).
    steps: list[tuple[str, int, int]] = []
    x, y = n, m
    for d in range(found_d, -1, -1):
        v_prev = trace[d]
        k = x - y
        if d == 0:
            while x > 0 and y > 0:
                x -= 1
                y -= 1
                steps.append(("equal", x, y))
            break
        if k == -d or (k != d and v_prev.get(k - 1, -1) < v_prev.get(k + 1, -1)):
            prev_k = k + 1
        else:
            prev_k = k - 1
        prev_x = v_prev[prev_k]
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:
            x -= 1
            y -= 1
            steps.append(("equal", x, y))
        if x == prev_x:
            y -= 1
            steps.append(("insert", x, y))
        else:
            x -= 1
            steps.append(("delete", x, y))
    steps.reverse()
    return steps


def myers_diff(a: list[str], b: list[str]) -> list[EditOp]:
    """Compute a minimal edit script covering all elements of a and b."""
    n, m = len(a), len(b)
    if n == 0 and m == 0:
        return []
    if a == b:
        return [EditOp("equal", 0, n, 0, m)]

    # Strip common prefix and suffix for O(N) fast-path on unchanged edges.
    prefix = 0
    limit = min(n, m)
    while prefix < limit and a[prefix] == b[prefix]:
        prefix += 1

    suffix = 0
    while suffix < (n - prefix) and suffix < (m - prefix) and a[n - 1 - suffix] == b[m - 1 - suffix]:
        suffix += 1

    a_mid = a[prefix : n - suffix]
    b_mid = b[prefix : m - suffix]

    ops: list[EditOp] = []
    if prefix > 0:
        ops.append(EditOp("equal", 0, prefix, 0, prefix))

    # Coalesce raw steps in the middle window into EditOp spans.
    raw = _myers_raw_edits(a_mid, b_mid)
    idx = 0
    while idx < len(raw):
        kind, ai, bi = raw[idx]
        if kind == "equal":
            start_a, start_b = ai, bi
            while idx < len(raw) and raw[idx][0] == "equal":
                idx += 1
            end_a = raw[idx - 1][1] + 1
            end_b = raw[idx - 1][2] + 1
            ops.append(EditOp("equal", prefix + start_a, prefix + end_a, prefix + start_b, prefix + end_b))
        else:
            del_start = del_end = ai
            ins_start = ins_end = bi
            has_del = False
            has_ins = False
            while idx < len(raw) and raw[idx][0] != "equal":
                rk, rai, rbi = raw[idx]
                if rk == "delete":
                    if not has_del:
                        del_start = rai
                        has_del = True
                    del_end = rai + 1
                else:
                    if not has_ins:
                        ins_start = rbi
                        has_ins = True
                    ins_end = rbi + 1
                idx += 1
            if has_del and has_ins:
                ops.append(EditOp("replace", prefix + del_start, prefix + del_end, prefix + ins_start, prefix + ins_end))
            elif has_del:
                ops.append(EditOp("delete", prefix + del_start, prefix + del_end, prefix + ins_start, prefix + ins_start))
            else:
                ops.append(EditOp("insert", prefix + del_start, prefix + del_start, prefix + ins_start, prefix + ins_end))

    if suffix > 0:
        ops.append(EditOp("equal", n - suffix, n, m - suffix, m))
    return ops


def _ensure_nl(s: str) -> str:
    if s and not s.endswith("\n"):
        return s + "\n"
    return s


def _equal_map(base_lines: list[str], target_lines: list[str]) -> dict[int, int]:
    mapping: dict[int, int] = {}
    for op in myers_diff(base_lines, target_lines):
        if op.tag == "equal":
            for offset in range(op.a_end - op.a_start):
                mapping[op.a_start + offset] = op.b_start + offset
    return mapping


def merge_lines(
    base: str,
    ours: str,
    theirs: str,
    *,
    ours_label: str = "ours",
    base_label: str = "base",
    theirs_label: str = "theirs",
) -> TextMergeResult:
    """Line-level 3-way merge using exact diff3 conflict markers."""
    if ours == theirs:
        return TextMergeResult(ours, False, 0)
    if ours == base:
        return TextMergeResult(theirs, False, 0)
    if theirs == base:
        return TextMergeResult(ours, False, 0)

    base_lines = base.splitlines(keepends=True) if base else []
    ours_lines = ours.splitlines(keepends=True) if ours else []
    theirs_lines = theirs.splitlines(keepends=True) if theirs else []

    ours_map = _equal_map(base_lines, ours_lines)
    theirs_map = _equal_map(base_lines, theirs_lines)

    sync_points: list[tuple[int, int, int]] = [
        (bi, ours_map[bi], theirs_map[bi])
        for bi in range(len(base_lines))
        if bi in ours_map and bi in theirs_map
    ]
    sync_points.append((len(base_lines), len(ours_lines), len(theirs_lines)))

    out_parts: list[str] = []
    conflict_count = 0
    b_prev = o_prev = t_prev = 0

    for bi, oi, ti in sync_points:
        b_chunk = base_lines[b_prev:bi]
        o_chunk = ours_lines[o_prev:oi]
        t_chunk = theirs_lines[t_prev:ti]

        if b_chunk or o_chunk or t_chunk:
            if o_chunk == b_chunk:
                out_parts.extend(t_chunk)
            elif t_chunk == b_chunk:
                out_parts.extend(o_chunk)
            elif o_chunk == t_chunk:
                out_parts.extend(o_chunk)
            else:
                conflict_count += 1
                out_parts.append(f"<<<<<<< {ours_label}\n")
                out_parts.append(_ensure_nl("".join(o_chunk)))
                out_parts.append(f"||||||| {base_label}\n")
                out_parts.append(_ensure_nl("".join(b_chunk)))
                out_parts.append("=======\n")
                out_parts.append(_ensure_nl("".join(t_chunk)))
                out_parts.append(f">>>>>>> {theirs_label}\n")

        if bi < len(base_lines):
            out_parts.append(base_lines[bi])
            b_prev = bi + 1
            o_prev = oi + 1
            t_prev = ti + 1

    return TextMergeResult("".join(out_parts), conflict_count > 0, conflict_count)
EOF

cat <<'EOF' > vcsmerge/rename.py
from __future__ import annotations

import difflib
import hashlib
from collections import Counter
from pathlib import PurePosixPath

from .dag import Blob


def _chunk_counter(data: bytes, chunk_size: int = 32) -> Counter[bytes]:
    if len(data) <= chunk_size:
        return Counter((data,))
    return Counter(data[i : i + chunk_size] for i in range(0, len(data), chunk_size))


def _dice_bytes(a: Counter[bytes], b: Counter[bytes]) -> float:
    total_a = sum(k * v for k, v in ((len(item), cnt) for item, cnt in a.items()))
    total_b = sum(k * v for k, v in ((len(item), cnt) for item, cnt in b.items()))
    if total_a + total_b == 0:
        return 1.0
    common = 0
    for item, cnt in a.items():
        other = b.get(item, 0)
        if other:
            common += len(item) * (cnt if cnt < other else other)
    return (2.0 * common) / (total_a + total_b)


def similarity_score(a: bytes, b: bytes) -> float:
    """Compute content similarity in [0.0, 1.0]."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0

    is_bin = b"\x00" in a or b"\x00" in b
    if is_bin:
        score = _dice_bytes(_chunk_counter(a, 16), _chunk_counter(b, 16))
        if len(a) + len(b) <= 4096:
            score = max(score, difflib.SequenceMatcher(None, a, b).ratio())
        return min(1.0, max(0.0, score))

    # Text similarity: combine line-multiset Dice with SequenceMatcher for short/edited lines.
    a_lines = Counter(a.splitlines(keepends=True))
    b_lines = Counter(b.splitlines(keepends=True))
    line_score = _dice_bytes(a_lines, b_lines)
    if len(a) + len(b) <= 8192:
        seq_score = difflib.SequenceMatcher(None, a, b).ratio()
        return min(1.0, max(line_score, seq_score))
    return min(1.0, max(0.0, line_score))


def detect_renames(
    base_tree: dict[str, Blob],
    target_tree: dict[str, Blob],
    threshold: float = 0.5,
) -> dict[str, str]:
    """Detect 1-to-1 renames from deleted base_tree paths to added target_tree paths."""
    deleted = sorted(set(base_tree) - set(target_tree))
    added = sorted(set(target_tree) - set(base_tree))
    if not deleted or not added:
        return {}

    renames: dict[str, str] = {}
    used_old: set[str] = set()
    used_new: set[str] = set()

    # Phase 1: exact content matches via SHA-256, preferring identical basenames.
    added_by_hash: dict[str, list[str]] = {}
    for np in added:
        h = hashlib.sha256(target_tree[np].content).hexdigest()
        added_by_hash.setdefault(h, []).append(np)

    for op in deleted:
        h = hashlib.sha256(base_tree[op].content).hexdigest()
        candidates = [np for np in added_by_hash.get(h, []) if np not in used_new]
        if not candidates:
            continue
        old_name = PurePosixPath(op).name
        candidates.sort(key=lambda np: (0 if PurePosixPath(np).name == old_name else 1, np))
        chosen = candidates[0]
        renames[op] = chosen
        used_old.add(op)
        used_new.add(chosen)

    # Phase 2: similarity-based greedy matching for remaining pairs.
    rem_deleted = [op for op in deleted if op not in used_old]
    rem_added = [np for np in added if np not in used_new]
    if not rem_deleted or not rem_added:
        return renames

    scored: list[tuple[float, int, str, str]] = []
    for op in rem_deleted:
        old_blob = base_tree[op]
        old_name = PurePosixPath(op).name
        for np in rem_added:
            new_blob = target_tree[np]
            score = similarity_score(old_blob.content, new_blob.content)
            if score >= threshold:
                same_name = 0 if PurePosixPath(np).name == old_name else 1
                scored.append((-score, same_name, op, np))

    scored.sort()
    for _neg_score, _same_name, op, np in scored:
        if op in used_old or np in used_new:
            continue
        renames[op] = np
        used_old.add(op)
        used_new.add(np)

    return renames
EOF

cat <<'EOF' > vcsmerge/merge.py
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .dag import MODE_SYMLINK, Blob, Commit, CommitDAG
from .diff import merge_lines
from .rename import detect_renames


class ConflictKind(str, Enum):
    CONTENT = "CONTENT"
    BINARY = "BINARY"
    MODE = "MODE"
    MODIFY_DELETE = "MODIFY_DELETE"
    ADD_ADD = "ADD_ADD"
    RENAME_RENAME = "RENAME_RENAME"
    RENAME_DELETE = "RENAME_DELETE"
    RENAME_ADD = "RENAME_ADD"
    DIRECTORY_FILE = "DIRECTORY_FILE"


@dataclass(frozen=True)
class Conflict:
    path: str
    kind: ConflictKind
    message: str
    sides: dict[str, str] = field(default_factory=dict)


@dataclass
class MergeResult:
    tree: dict[str, Blob]
    conflicts: list[Conflict] = field(default_factory=list)
    renames_ours: dict[str, str] = field(default_factory=dict)
    renames_theirs: dict[str, str] = field(default_factory=dict)
    virtual_bases_used: int = 0
    lcas: list[str] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return len(self.conflicts) == 0


@dataclass
class _StagedEntry:
    blob: Blob
    origin_kind: str  # "merged" | "ours_rename" | "theirs_rename" | "ours_add" | "theirs_add" | "ours_moddel" | "theirs_moddel"
    source_path: str


def _merge_modes(
    path: str,
    b_mode: str | None,
    o_mode: str,
    t_mode: str,
    conflicts: list[Conflict],
) -> tuple[str, bool]:
    if o_mode == t_mode:
        return o_mode, False
    if b_mode is not None:
        if o_mode == b_mode:
            return t_mode, False
        if t_mode == b_mode:
            return o_mode, False
    conflicts.append(
        Conflict(
            path=path,
            kind=ConflictKind.MODE,
            message=f"Mode conflict on {path}: ours={o_mode}, theirs={t_mode}",
            sides={"ours": o_mode, "theirs": t_mode},
        )
    )
    return o_mode, True


def _merge_blobs(
    path: str,
    b: Blob | None,
    o: Blob,
    t: Blob,
    *,
    ours_label: str,
    base_label: str,
    theirs_label: str,
    conflicts: list[Conflict],
    add_add: bool = False,
) -> Blob:
    if o == t:
        return o
    if b is not None and o == b:
        return t
    if b is not None and t == b:
        return o

    merged_mode, mode_conflict = _merge_modes(path, b.mode if b is not None else None, o.mode, t.mode, conflicts)

    # Content equality fast path (e.g., mode-only conflict or change).
    if o.content == t.content:
        return Blob(o.content, merged_mode)
    if b is not None and o.content == b.content:
        return Blob(t.content, merged_mode)
    if b is not None and t.content == b.content:
        return Blob(o.content, merged_mode)

    # Symlink vs non-symlink type conflict: avoid merging symlink target as text.
    if mode_conflict and (o.mode == MODE_SYMLINK or t.mode == MODE_SYMLINK):
        return Blob(o.content, merged_mode)

    is_bin = o.is_binary or t.is_binary or (b is not None and b.is_binary)
    if is_bin:
        conflicts.append(
            Conflict(
                path=path,
                kind=ConflictKind.BINARY,
                message=f"Binary conflict on {path}",
                sides={"ours": "binary", "theirs": "binary"},
            )
        )
        return Blob(o.content, merged_mode)

    b_text = b.content.decode("utf-8") if b is not None else ""
    o_text = o.content.decode("utf-8")
    t_text = t.content.decode("utf-8")
    text_res = merge_lines(
        b_text,
        o_text,
        t_text,
        ours_label=ours_label,
        base_label=base_label,
        theirs_label=theirs_label,
    )
    if text_res.has_conflict:
        kind = ConflictKind.ADD_ADD if (add_add or b is None) else ConflictKind.CONTENT
        conflicts.append(
            Conflict(
                path=path,
                kind=kind,
                message=f"{kind.value} conflict in {path}",
                sides={"ours": path, "theirs": path},
            )
        )
    return Blob(text_res.content.encode("utf-8"), merged_mode)


def _dir_prefixes(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def merge_trees(
    base: dict[str, Blob],
    ours: dict[str, Blob],
    theirs: dict[str, Blob],
    *,
    rename_threshold: float = 0.5,
    ours_label: str = "ours",
    base_label: str = "base",
    theirs_label: str = "theirs",
) -> MergeResult:
    """Perform a full 3-way tree merge with rename, binary, mode, and D/F handling."""
    renames_ours = detect_renames(base, ours, threshold=rename_threshold)
    renames_theirs = detect_renames(base, theirs, threshold=rename_threshold)

    conflicts: list[Conflict] = []
    staged: dict[str, list[_StagedEntry]] = {}

    def stage(dst: str, blob: Blob, origin_kind: str, source_path: str) -> None:
        staged.setdefault(dst, []).append(_StagedEntry(blob, origin_kind, source_path))

    # Pass A: process all paths present in base.
    for bp in sorted(base):
        b_blob = base[bp]
        in_ro = bp in renames_ours
        in_rt = bp in renames_theirs
        o_dst = renames_ours[bp] if in_ro else (bp if bp in ours else None)
        t_dst = renames_theirs[bp] if in_rt else (bp if bp in theirs else None)

        if o_dst is None and t_dst is None:
            # Deleted on both sides.
            continue

        if o_dst is not None and t_dst is not None and o_dst == t_dst:
            # Neither renamed, or both renamed to the exact same destination path.
            merged = _merge_blobs(
                o_dst,
                b_blob,
                ours[o_dst],
                theirs[t_dst],
                ours_label=ours_label,
                base_label=base_label,
                theirs_label=theirs_label,
                conflicts=conflicts,
            )
            stage(o_dst, merged, "merged", bp)
            continue

        if in_ro and in_rt:
            # 1-to-2 rename/rename conflict: keep both destination files.
            assert o_dst is not None and t_dst is not None
            conflicts.append(
                Conflict(
                    path=bp,
                    kind=ConflictKind.RENAME_RENAME,
                    message=f"Rename/rename conflict for {bp}: ours->{o_dst}, theirs->{t_dst}",
                    sides={"base": bp, "ours": o_dst, "theirs": t_dst},
                )
            )
            stage(o_dst, ours[o_dst], "ours_rename", bp)
            stage(t_dst, theirs[t_dst], "theirs_rename", bp)
            continue

        if in_ro and t_dst is None:
            assert o_dst is not None
            conflicts.append(
                Conflict(
                    path=o_dst,
                    kind=ConflictKind.RENAME_DELETE,
                    message=f"Rename/delete conflict: ours renamed {bp}->{o_dst}, theirs deleted {bp}",
                    sides={"base": bp, "ours": o_dst},
                )
            )
            stage(o_dst, ours[o_dst], "ours_rename", bp)
            continue

        if in_rt and o_dst is None:
            assert t_dst is not None
            conflicts.append(
                Conflict(
                    path=t_dst,
                    kind=ConflictKind.RENAME_DELETE,
                    message=f"Rename/delete conflict: theirs renamed {bp}->{t_dst}, ours deleted {bp}",
                    sides={"base": bp, "theirs": t_dst},
                )
            )
            stage(t_dst, theirs[t_dst], "theirs_rename", bp)
            continue

        if in_ro and t_dst == bp:
            assert o_dst is not None
            merged = _merge_blobs(
                o_dst,
                b_blob,
                ours[o_dst],
                theirs[bp],
                ours_label=ours_label,
                base_label=base_label,
                theirs_label=theirs_label,
                conflicts=conflicts,
            )
            stage(o_dst, merged, "ours_rename", bp)
            continue

        if in_rt and o_dst == bp:
            assert t_dst is not None
            merged = _merge_blobs(
                t_dst,
                b_blob,
                ours[bp],
                theirs[t_dst],
                ours_label=ours_label,
                base_label=base_label,
                theirs_label=theirs_label,
                conflicts=conflicts,
            )
            stage(t_dst, merged, "theirs_rename", bp)
            continue

        if o_dst == bp and t_dst is None:
            if ours[bp] == b_blob:
                continue
            conflicts.append(
                Conflict(
                    path=bp,
                    kind=ConflictKind.MODIFY_DELETE,
                    message=f"Modify/delete conflict on {bp}: ours modified, theirs deleted",
                    sides={"ours": bp},
                )
            )
            stage(bp, ours[bp], "ours_moddel", bp)
            continue

        if t_dst == bp and o_dst is None:
            if theirs[bp] == b_blob:
                continue
            conflicts.append(
                Conflict(
                    path=bp,
                    kind=ConflictKind.MODIFY_DELETE,
                    message=f"Modify/delete conflict on {bp}: ours deleted, theirs modified",
                    sides={"theirs": bp},
                )
            )
            stage(bp, theirs[bp], "theirs_moddel", bp)
            continue

    # Pass B: process pure additions (not in base and not rename destinations).
    o_rename_dsts = set(renames_ours.values())
    t_rename_dsts = set(renames_theirs.values())
    o_pure_adds = set(ours) - set(base) - o_rename_dsts
    t_pure_adds = set(theirs) - set(base) - t_rename_dsts

    for path in sorted(o_pure_adds | t_pure_adds):
        in_o = path in o_pure_adds
        in_t = path in t_pure_adds
        if in_o and in_t:
            if ours[path] == theirs[path]:
                stage(path, ours[path], "merged", path)
            else:
                merged = _merge_blobs(
                    path,
                    None,
                    ours[path],
                    theirs[path],
                    ours_label=ours_label,
                    base_label=base_label,
                    theirs_label=theirs_label,
                    conflicts=conflicts,
                    add_add=True,
                )
                stage(path, merged, "merged", path)
        elif in_o:
            stage(path, ours[path], "ours_add", path)
        else:
            stage(path, theirs[path], "theirs_add", path)

    # Pass C: resolve destination collisions (rename/add, 2-to-1 rename/rename).
    out_tree: dict[str, Blob] = {}
    for path in sorted(staged):
        entries = staged[path]
        if len(entries) == 1:
            out_tree[path] = entries[0].blob
            continue
        # If all colliding entries are identical blobs, resolve cleanly.
        first_blob = entries[0].blob
        if all(e.blob == first_blob for e in entries[1:]):
            out_tree[path] = first_blob
            continue
        # Record RENAME_ADD collision deterministically.
        sides: dict[str, str] = {}
        for idx, e in enumerate(entries):
            label = "ours" if e.origin_kind.startswith("ours") else (
                "theirs" if e.origin_kind.startswith("theirs") else f"entry_{idx}"
            )
            if label in sides:
                label = f"{label}_{idx}"
            sides[label] = e.source_path
        conflicts.append(
            Conflict(
                path=path,
                kind=ConflictKind.RENAME_ADD,
                message=f"Destination collision at {path}",
                sides=sides,
            )
        )
        # Prefer ours entry deterministically; otherwise first entry.
        chosen = next((e for e in entries if e.origin_kind.startswith("ours")), entries[0])
        out_tree[path] = chosen.blob

    # Pass D: detect and resolve directory/file (D/F) conflicts.
    all_paths = sorted(out_tree)
    dir_prefixes: set[str] = set()
    for path in all_paths:
        dir_prefixes.update(_dir_prefixes(path))

    df_paths = sorted(p for p in all_paths if p in dir_prefixes)
    for fp in df_paths:
        blob = out_tree.pop(fp)
        alt_path = f"{fp}~file"
        counter = 1
        while alt_path in out_tree:
            alt_path = f"{fp}~file{counter}"
            counter += 1
        out_tree[alt_path] = blob
        conflicts.append(
            Conflict(
                path=fp,
                kind=ConflictKind.DIRECTORY_FILE,
                message=f"Directory/file conflict at {fp}; file retained at {alt_path}",
                sides={"file": alt_path, "directory": f"{fp}/"},
            )
        )

    return MergeResult(
        tree=out_tree,
        conflicts=conflicts,
        renames_ours=renames_ours,
        renames_theirs=renames_theirs,
        virtual_bases_used=0,
        lcas=[],
    )


def merge_commits(
    dag: CommitDAG,
    ours_id: str,
    theirs_id: str,
    *,
    rename_threshold: float = 0.5,
    ours_label: str = "ours",
    base_label: str = "base",
    theirs_label: str = "theirs",
) -> MergeResult:
    """Recursive 3-way commit merge with virtual merge base construction for criss-cross DAGs."""
    # Validate commit existence eagerly.
    ours_commit = dag.get(ours_id)
    theirs_commit = dag.get(theirs_id)

    if ours_id == theirs_id:
        return MergeResult(tree=dict(ours_commit.tree), lcas=[ours_id])
    if dag.is_ancestor(ours_id, theirs_id):
        return MergeResult(tree=dict(theirs_commit.tree), lcas=[ours_id])
    if dag.is_ancestor(theirs_id, ours_id):
        return MergeResult(tree=dict(ours_commit.tree), lcas=[theirs_id])

    work_dag = dag.clone()
    virtual_counter = [0]
    virtual_cache: dict[tuple[str, str], dict[str, Blob]] = {}
    in_progress: set[tuple[str, str]] = set()

    def build_base_tree(lcas: list[str], depth: int) -> dict[str, Blob]:
        if not lcas:
            return {}
        if len(lcas) == 1:
            return work_dag.get(lcas[0]).tree
        if depth > 64:
            raise ValueError("Exceeded maximum recursive virtual merge base depth")

        cur_id = lcas[0]
        for nxt_id in lcas[1:]:
            if work_dag.is_ancestor(cur_id, nxt_id):
                cur_id = nxt_id
                continue
            if work_dag.is_ancestor(nxt_id, cur_id):
                continue
            pair = (cur_id, nxt_id) if cur_id < nxt_id else (nxt_id, cur_id)
            if pair in virtual_cache:
                v_tree = virtual_cache[pair]
            else:
                if pair in in_progress:
                    raise ValueError(f"Cycle detected while constructing virtual base for {pair}")
                in_progress.add(pair)
                try:
                    sub_lcas = work_dag.lowest_common_ancestors(pair[0], pair[1])
                    sub_base = build_base_tree(sub_lcas, depth + 1)
                    sub_res = merge_trees(
                        sub_base,
                        work_dag.get(pair[0]).tree,
                        work_dag.get(pair[1]).tree,
                        rename_threshold=rename_threshold,
                        ours_label="ours",
                        base_label="base",
                        theirs_label="theirs",
                    )
                    v_tree = sub_res.tree
                    virtual_cache[pair] = v_tree
                    virtual_counter[0] += 1
                finally:
                    in_progress.discard(pair)
            v_id = f"__virtual__:{pair[0]}+{pair[1]}"
            if v_id not in work_dag._commits:
                work_dag.add_commit(Commit(v_id, (pair[0], pair[1]), v_tree, "virtual merge base"))
            cur_id = v_id
        return work_dag.get(cur_id).tree

    lcas = work_dag.lowest_common_ancestors(ours_id, theirs_id)
    base_tree = build_base_tree(lcas, 0)

    res = merge_trees(
        base_tree,
        ours_commit.tree,
        theirs_commit.tree,
        rename_threshold=rename_threshold,
        ours_label=ours_label,
        base_label=base_label,
        theirs_label=theirs_label,
    )
    res.virtual_bases_used = virtual_counter[0]
    res.lcas = lcas
    return res
EOF
