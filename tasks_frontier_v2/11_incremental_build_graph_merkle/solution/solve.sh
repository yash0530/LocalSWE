#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > bgraph/digest.py
from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from pathlib import Path

from .deps import resolve_symlink_chain, validate_rel_path
from .errors import CycleError, MissingInputError


def hash_bytes(data: bytes, tag: bytes = b"B") -> str:
    h = hashlib.sha256()
    h.update(tag)
    h.update(b"\x00")
    h.update(str(len(data)).encode("ascii"))
    h.update(b":")
    h.update(data)
    return h.hexdigest()


def digest_mapping(items: Mapping[str, str], tag: bytes = b"M") -> str:
    h = hashlib.sha256()
    h.update(tag)
    h.update(b"\x00")
    for key in sorted(items):
        k = key.encode("utf-8")
        v = items[key].encode("utf-8")
        h.update(f"{len(k)}:".encode("ascii"))
        h.update(k)
        h.update(f"{len(v)}:".encode("ascii"))
        h.update(v)
    return h.hexdigest()


def _update_field(h: "hashlib._Hash", value: bytes) -> None:
    h.update(f"{len(value)}:".encode("ascii"))
    h.update(value)


def _digest_entry(base: Path, path: Path, rel_posix: str, active_dirs: set[tuple[int, int]]) -> str:
    if not os.path.lexists(path):
        raise MissingInputError(f"Missing input path: {rel_posix}")

    st = os.lstat(path)
    mode = stat.S_IMODE(st.st_mode)

    if stat.S_ISLNK(st.st_mode):
        raw_target = os.readlink(path)
        resolved = resolve_symlink_chain(base, path)
        if not os.path.lexists(resolved):
            raise MissingInputError(f"Dangling symlink: {rel_posix} -> {raw_target}")
        resolved_rel = os.path.relpath(resolved, base).replace(os.sep, "/")
        resolved_digest = _digest_entry(base, resolved, resolved_rel, active_dirs)
        h = hashlib.sha256()
        h.update(b"L\x00")
        _update_field(h, rel_posix.encode("utf-8"))
        _update_field(h, f"{mode:o}".encode("ascii"))
        _update_field(h, raw_target.encode("utf-8"))
        _update_field(h, resolved_digest.encode("ascii"))
        return h.hexdigest()

    if stat.S_ISDIR(st.st_mode):
        dir_key = (st.st_dev, st.st_ino)
        if dir_key in active_dirs:
            raise CycleError(f"Directory symlink cycle detected at: {rel_posix}")
        active_dirs.add(dir_key)
        try:
            entries = sorted(os.listdir(path))
            h = hashlib.sha256()
            h.update(b"D\x00")
            _update_field(h, rel_posix.encode("utf-8"))
            _update_field(h, f"{mode:o}".encode("ascii"))
            _update_field(h, str(len(entries)).encode("ascii"))
            for name in entries:
                child_path = path / name
                child_rel = name if rel_posix == "." else f"{rel_posix}/{name}"
                child_digest = _digest_entry(base, child_path, child_rel, active_dirs)
                _update_field(h, name.encode("utf-8"))
                _update_field(h, child_digest.encode("ascii"))
            return h.hexdigest()
        finally:
            active_dirs.remove(dir_key)

    if stat.S_ISREG(st.st_mode):
        content_hash = hashlib.sha256()
        with open(path, "rb") as fh:
            while chunk := fh.read(65536):
                content_hash.update(chunk)
        h = hashlib.sha256()
        h.update(b"F\x00")
        _update_field(h, rel_posix.encode("utf-8"))
        _update_field(h, f"{mode:o}".encode("ascii"))
        _update_field(h, str(st.st_size).encode("ascii"))
        _update_field(h, content_hash.hexdigest().encode("ascii"))
        return h.hexdigest()

    # Special files (FIFO, socket, etc.)
    h = hashlib.sha256()
    h.update(b"O\x00")
    _update_field(h, rel_posix.encode("utf-8"))
    _update_field(h, f"{st.st_mode:o}".encode("ascii"))
    return h.hexdigest()


def digest_path(root: Path, rel_path: str) -> str:
    """Compute a deterministic, mtime-independent Merkle SHA-256 digest."""
    base = Path(os.path.realpath(root))
    norm_rel, candidate = validate_rel_path(base, rel_path, allow_symlink_leaf=True)
    return _digest_entry(base, candidate, norm_rel, set())
EOF

cat <<'EOF' > bgraph/store.py
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .errors import StoreCorruptionError


def _atomic_write_bytes(dest: Path, data: bytes, mode: int | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            view = memoryview(data)
            written = 0
            while written < len(view):
                n = fh.write(view[written:])
                if n is None:
                    written = len(view)
                else:
                    written += n
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class ContentStore:
    """Atomic, integrity-verified content-addressed blob and metadata store."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.objects_dir = self.root / "objects"
        self.objects_dir.mkdir(parents=True, exist_ok=True)

    def blob_path(self, digest: str) -> Path:
        if len(digest) < 4 or not all(c in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid digest: {digest!r}")
        return self.objects_dir / digest[:2] / digest

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        dest = self.blob_path(digest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and self.verify(digest):
            return digest
        _atomic_write_bytes(dest, data)
        return digest

    def get(self, digest: str) -> bytes:
        path = self.blob_path(digest)
        if not path.is_file():
            raise FileNotFoundError(f"CAS object not found: {digest}")
        data = path.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            raise StoreCorruptionError(
                f"CAS object corruption detected for {digest}: actual hash {actual}"
            )
        return data

    def exists(self, digest: str) -> bool:
        return self.verify(digest)

    def verify(self, digest: str) -> bool:
        try:
            self.get(digest)
            return True
        except (FileNotFoundError, StoreCorruptionError, ValueError, OSError):
            return False

    def delete(self, digest: str) -> None:
        path = self.blob_path(digest)
        if path.exists() or path.is_symlink():
            path.unlink()

    def save_json(self, name: str, data: Any) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        dest = self.root / name
        payload = json.dumps(data, indent=2, sort_keys=True).encode("utf-8")
        _atomic_write_bytes(dest, payload)

    def load_json(self, name: str, default: Any = None) -> Any:
        path = self.root / name
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return default
EOF

cat <<'EOF' > bgraph/deps.py
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .errors import BuildError, CycleError, DepfileError, SecurityError


def _is_within(base: Path, target: Path) -> bool:
    try:
        target.relative_to(base)
        return True
    except ValueError:
        return False


def _ensure_within(base: Path, target: Path, label: str) -> None:
    if not _is_within(base, target):
        raise SecurityError(f"Path escapes workspace root: {label!r}")


def _resolve_component_path(base: Path, raw_abs: Path, label: str) -> Path:
    """Resolve symlinks step by step while enforcing containment and cycle safety."""
    resolved = base
    rel = raw_abs.relative_to(base)
    visited_links: set[Path] = set()
    hops = 0
    max_hops = 64

    parts = list(rel.parts)
    idx = 0
    while idx < len(parts):
        part = parts[idx]
        idx += 1
        if part in ("", "."):
            continue
        if part == "..":
            resolved = resolved.parent
            _ensure_within(base, resolved, label)
            continue
        candidate = resolved / part
        _ensure_within(base, candidate, label)
        if os.path.islink(candidate):
            is_leaf = idx == len(parts)
            # Only follow intermediate symlinks during path resolution;
            # keep leaf intact for caller unless caller calls resolve_symlink_chain.
            if not is_leaf:
                if candidate in visited_links:
                    raise CycleError(f"Symlink cycle detected while resolving {label!r}")
                visited_links.add(candidate)
                hops += 1
                if hops > max_hops:
                    raise CycleError(f"Symlink chain too deep (possible cycle): {label!r}")
                link_target = os.readlink(candidate)
                if os.path.isabs(link_target):
                    joined = Path(os.path.normpath(link_target))
                    _ensure_within(base, joined, label)
                    new_parts = list(joined.relative_to(base).parts)
                    resolved = base
                else:
                    joined = Path(os.path.normpath(str(resolved / link_target)))
                    _ensure_within(base, joined, label)
                    new_parts = list(joined.relative_to(base).parts)
                    resolved = base
                parts = new_parts + parts[idx:]
                idx = 0
                continue
        resolved = candidate
    return resolved


def resolve_symlink_chain(root: Path, path: Path) -> Path:
    base = Path(os.path.realpath(root))
    raw = Path(path)
    if not raw.is_absolute():
        cur = Path(os.path.normpath(str(base / raw)))
    else:
        cur = Path(os.path.normpath(str(raw)))
    _ensure_within(base, cur, str(path))

    visited: set[Path] = set()
    hops = 0
    max_hops = 64

    while True:
        # First verify no parent component escapes or cycles.
        cur = _resolve_component_path(base, cur, str(path))
        if not os.path.islink(cur):
            _ensure_within(base, cur, str(path))
            return cur
        if cur in visited:
            raise CycleError(f"Symlink cycle detected at: {path}")
        visited.add(cur)
        hops += 1
        if hops > max_hops:
            raise CycleError(f"Symlink chain too deep (possible cycle): {path}")
        raw_target = os.readlink(cur)
        if os.path.isabs(raw_target):
            # Canonicalize target parent only if it exists, otherwise normpath.
            real_target = Path(os.path.realpath(raw_target)) if os.path.exists(raw_target) else Path(os.path.normpath(raw_target))
            if not _is_within(base, Path(os.path.normpath(raw_target))) and not _is_within(base, real_target):
                raise SecurityError(f"Symlink escapes workspace root: {path} -> {raw_target}")
            cur = Path(os.path.normpath(raw_target))
        else:
            cur = Path(os.path.normpath(str(cur.parent / raw_target)))
        _ensure_within(base, cur, f"{path} -> {raw_target}")


def validate_rel_path(root: Path, rel_path: str, *, allow_symlink_leaf: bool = True) -> tuple[str, Path]:
    if not rel_path or "\x00" in rel_path:
        raise SecurityError(f"Invalid path: {rel_path!r}")
    if os.path.isabs(rel_path):
        raise SecurityError(f"Absolute path not allowed: {rel_path!r}")

    base = Path(os.path.realpath(root))
    joined = Path(os.path.normpath(str(base / rel_path)))
    _ensure_within(base, joined, rel_path)

    # Check lexical symlink resolution on intermediate components
    resolved = _resolve_component_path(base, joined, rel_path)
    _ensure_within(base, resolved, rel_path)

    if os.path.islink(resolved):
        if not allow_symlink_leaf:
            raise SecurityError(f"Symlink not allowed here: {rel_path!r}")
        # Ensure leaf symlink does not escape root or loop
        resolve_symlink_chain(base, resolved)

    norm_rel = os.path.relpath(resolved, base).replace(os.sep, "/")
    return norm_rel, resolved


def _tokenize_make_rhs(rhs: str) -> list[str]:
    tokens: list[str] = []
    cur: list[str] = []
    in_token = False
    i = 0
    n = len(rhs)
    while i < n:
        ch = rhs[i]
        if ch == "#":
            # Comment begins only when unescaped outside/at token boundary
            if not in_token:
                break
            cur.append(ch)
            i += 1
        elif ch == "\\" and i + 1 < n:
            nxt = rhs[i + 1]
            if nxt in (" ", "\t", "#", ":", "\\"):
                cur.append(nxt)
                in_token = True
                i += 2
            else:
                cur.append(ch)
                in_token = True
                i += 1
        elif ch == "$" and i + 1 < n and rhs[i + 1] == "$":
            cur.append("$")
            in_token = True
            i += 2
        elif ch in (" ", "\t", "\r", "\n"):
            if in_token:
                tokens.append("".join(cur))
                cur.clear()
                in_token = False
            i += 1
        else:
            cur.append(ch)
            in_token = True
            i += 1
    if in_token:
        tokens.append("".join(cur))
    return tokens


def _split_rule_colon(line: str) -> str | None:
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "#":
            return None
        if ch == ":":
            return line[i + 1 :]
        i += 1
    return None


def parse_depfile(text: str, *, root: Path | None = None) -> list[str]:
    # Normalize CRLF and join backslash-newline continuations.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    joined_lines: list[str] = []
    buf = ""
    for line in normalized.split("\n"):
        if line.endswith("\\"):
            # Count trailing backslashes; odd means continuation.
            bs = len(line) - len(line.rstrip("\\"))
            if bs % 2 == 1:
                buf += line[:-1] + " "
                continue
        buf += line
        joined_lines.append(buf)
        buf = ""
    if buf:
        joined_lines.append(buf)

    deps: set[str] = set()
    for line in joined_lines:
        stripped = line.lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            continue
        rhs = _split_rule_colon(stripped)
        if rhs is None:
            raise DepfileError(f"Malformed depfile rule: {line!r}")
        for raw_token in _tokenize_make_rhs(rhs):
            if root is not None:
                norm, _ = validate_rel_path(root, raw_token)
                deps.add(norm)
            else:
                deps.add(raw_token)
    return sorted(deps)


def topo_sort(targets: Mapping[str, Any], requested: Sequence[str] | None = None) -> list[str]:
    if requested is None:
        roots = sorted(targets.keys())
    else:
        roots = list(requested)
        for name in roots:
            if name not in targets:
                raise BuildError(f"Unknown target: {name}")

    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    order: list[str] = []

    def visit(name: str) -> None:
        st = state.get(name, 0)
        if st == 2:
            return
        if st == 1:
            raise CycleError(f"Dependency cycle involving target {name!r}")
        if name not in targets:
            raise BuildError(f"Missing dependency target: {name!r}")
        state[name] = 1
        target = targets[name]
        for dep in sorted(target.deps):
            visit(dep)
        state[name] = 2
        order.append(name)

    for r in roots:
        visit(r)
    return order
EOF

cat <<'EOF' > bgraph/executor.py
from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .deps import parse_depfile, topo_sort, validate_rel_path
from .digest import digest_mapping, digest_path
from .errors import ActionFailedError, BuildError, MissingInputError, StoreCorruptionError
from .store import ContentStore

_MISSING_SENTINEL = "<MISSING>"


@dataclass(frozen=True)
class Target:
    name: str
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    deps: tuple[str, ...] = ()
    command: Callable[[BuildContext], None] | None = None
    depfile: str | None = None
    params: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class BuildContext:
    root: Path
    target: Target
    inputs: tuple[Path, ...]
    outputs: tuple[Path, ...]
    depfile: Path | None


@dataclass
class ActionResult:
    name: str
    status: str  # "executed" | "cached" | "restored"
    digest: str
    outputs: dict[str, str]


@dataclass
class BuildResult:
    actions: dict[str, ActionResult]
    executed: list[str]
    cached: list[str]
    restored: list[str]
    pruned: list[str]


class BuildEngine:
    STATE_FILE = "state.json"

    def __init__(self, root: Path, cache_dir: Path | None = None) -> None:
        self.root = Path(os.path.realpath(root))
        self.store = ContentStore(
            Path(os.path.realpath(cache_dir)) if cache_dir is not None else self.root / ".bgraph"
        )
        self._targets: dict[str, Target] = {}

    def add_target(self, target: Target) -> None:
        if target.name in self._targets:
            raise BuildError(f"Duplicate target: {target.name!r}")
        self._targets[target.name] = target

    def remove_target(self, name: str) -> None:
        self._targets.pop(name, None)

    def set_targets(self, targets: Iterable[Target]) -> None:
        new_map: dict[str, Target] = {}
        for t in targets:
            if t.name in new_map:
                raise BuildError(f"Duplicate target: {t.name!r}")
            new_map[t.name] = t
        self._targets = new_map

    def _transitive_deps(self, name: str) -> set[str]:
        seen: set[str] = set()
        stack = list(self._targets[name].deps)
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in self._targets:
                continue
            seen.add(cur)
            stack.extend(self._targets[cur].deps)
        return seen

    def _validate_graph(self, order: Sequence[str]) -> dict[str, str]:
        output_owner: dict[str, str] = {}
        for name in order:
            t = self._targets[name]
            for inp in t.inputs:
                validate_rel_path(self.root, inp)
            for out in t.outputs:
                norm, _ = validate_rel_path(self.root, out, allow_symlink_leaf=False)
                if norm in output_owner:
                    raise BuildError(f"Output {norm!r} owned by both {output_owner[norm]!r} and {name!r}")
                output_owner[norm] = name
            if t.depfile is not None:
                validate_rel_path(self.root, t.depfile, allow_symlink_leaf=False)
        for name in order:
            t = self._targets[name]
            tdeps = self._transitive_deps(name)
            for inp in t.inputs:
                norm, _ = validate_rel_path(self.root, inp)
                owner = output_owner.get(norm)
                if owner is not None and owner not in tdeps:
                    raise BuildError(
                        f"Target {name!r} input {norm!r} collides with output of non-dependency target {owner!r}"
                    )
        return output_owner

    def _all_claimed_outputs(self) -> set[str]:
        claimed: set[str] = set()
        for t in self._targets.values():
            for out in t.outputs:
                norm, _ = validate_rel_path(self.root, out, allow_symlink_leaf=False)
                claimed.add(norm)
        return claimed

    def _load_state(self) -> dict[str, Any]:
        state = self.store.load_json(self.STATE_FILE, default={"targets": {}})
        if not isinstance(state, dict) or not isinstance(state.get("targets"), dict):
            return {"targets": {}}
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        self.store.save_json(self.STATE_FILE, state)

    def _compute_action_key(
        self,
        target: Target,
        input_digests: dict[str, str],
        dep_digests: dict[str, str],
        discovered_digests: dict[str, str],
    ) -> str:
        return digest_mapping(
            {
                "name": target.name,
                "outputs": ",".join(sorted(target.outputs)),
                "params": digest_mapping(target.params),
                "env": digest_mapping(target.env),
                "inputs": digest_mapping(input_digests),
                "deps": digest_mapping(dep_digests),
                "discovered_deps": digest_mapping(discovered_digests),
            },
            tag=b"ACTION",
        )

    def _write_output_from_cas(self, rel_path: str, blob_digest: str, mode: int) -> None:
        _, out_path = validate_rel_path(self.root, rel_path, allow_symlink_leaf=False)
        data = self.store.get(blob_digest)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".bgraph-tmp-", dir=str(out_path.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_name, mode)
            os.replace(tmp_name, out_path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _remove_rel_file(self, rel_path: str) -> bool:
        try:
            _, p = validate_rel_path(self.root, rel_path, allow_symlink_leaf=True)
        except Exception:
            p = self.root / rel_path
        if os.path.lexists(p) and (os.path.islink(p) or os.path.isfile(p)):
            os.unlink(p)
            return True
        return False

    def _cleanup_failed_target(self, norm_outputs: Sequence[str], norm_depfile: str | None) -> None:
        for rel_out in norm_outputs:
            self._remove_rel_file(rel_out)
        if norm_depfile is not None:
            self._remove_rel_file(norm_depfile)

    def _current_discovered_digests(self, prev_discovered: dict[str, str]) -> dict[str, str]:
        cur: dict[str, str] = {}
        for dep_rel in sorted(prev_discovered):
            validate_rel_path(self.root, dep_rel)
            try:
                cur[dep_rel] = digest_path(self.root, dep_rel)
            except MissingInputError:
                cur[dep_rel] = _MISSING_SENTINEL
        return cur

    def build(self, targets: Sequence[str] | None = None, *, prune_orphans: bool = True) -> BuildResult:
        order = topo_sort(self._targets, targets)
        self._validate_graph(order)
        claimed_outputs = self._all_claimed_outputs()

        state = self._load_state()
        target_states: dict[str, Any] = state.setdefault("targets", {})

        results: dict[str, ActionResult] = {}
        executed: list[str] = []
        cached: list[str] = []
        restored: list[str] = []
        pruned: list[str] = []

        dep_output_digests: dict[str, dict[str, str]] = {}

        for name in order:
            target = self._targets[name]
            norm_inputs = [validate_rel_path(self.root, p)[0] for p in target.inputs]
            norm_outputs = [validate_rel_path(self.root, p, allow_symlink_leaf=False)[0] for p in target.outputs]
            norm_depfile = (
                validate_rel_path(self.root, target.depfile, allow_symlink_leaf=False)[0]
                if target.depfile is not None
                else None
            )

            input_digests = {p: digest_path(self.root, p) for p in sorted(norm_inputs)}
            dep_digests = {
                d: digest_mapping(dep_output_digests.get(d, {}))
                for d in sorted(target.deps)
            }

            prev = target_states.get(name)
            prev_discovered: dict[str, str] = dict(prev.get("discovered_deps", {})) if prev else {}
            prev_outputs: dict[str, Any] = dict(prev.get("outputs", {})) if prev else {}

            discovered_digests = self._current_discovered_digests(prev_discovered)
            discovered_clean = (
                discovered_digests == prev_discovered
                and _MISSING_SENTINEL not in discovered_digests.values()
            )
            action_key = self._compute_action_key(target, input_digests, dep_digests, discovered_digests)

            # Check cache hit (only if discovered deps are completely unchanged)
            if prev and discovered_clean and prev.get("action_key") == action_key:
                outputs_meta: dict[str, dict[str, Any]] = prev.get("outputs", {})
                if set(outputs_meta.keys()) == set(norm_outputs):
                    cas_ok = all(self.store.exists(meta["digest"]) for meta in outputs_meta.values())
                    if cas_ok:
                        on_disk_ok = True
                        for rel_out, meta in outputs_meta.items():
                            out_path = self.root / rel_out
                            if not os.path.lexists(out_path) or os.path.islink(out_path) or not out_path.is_file():
                                on_disk_ok = False
                                break
                            cur_hash = digest_path(self.root, rel_out)
                            if cur_hash != meta.get("file_digest"):
                                on_disk_ok = False
                                break
                        if on_disk_ok:
                            out_map = {k: v["digest"] for k, v in outputs_meta.items()}
                            dep_output_digests[name] = out_map
                            results[name] = ActionResult(name, "cached", action_key, out_map)
                            cached.append(name)
                            continue
                        try:
                            for rel_out, meta in outputs_meta.items():
                                self._write_output_from_cas(rel_out, meta["digest"], meta.get("mode", 0o644))
                            out_map = {k: v["digest"] for k, v in outputs_meta.items()}
                            dep_output_digests[name] = out_map
                            results[name] = ActionResult(name, "restored", action_key, out_map)
                            restored.append(name)
                            continue
                        except StoreCorruptionError:
                            # Fall through to full rebuild on CAS corruption
                            pass

            # Execute action
            in_paths = tuple(self.root / p for p in norm_inputs)
            out_paths = tuple(self.root / p for p in norm_outputs)
            df_path = self.root / norm_depfile if norm_depfile is not None else None
            for op in out_paths:
                op.parent.mkdir(parents=True, exist_ok=True)
            if df_path is not None:
                df_path.parent.mkdir(parents=True, exist_ok=True)
                # Remove stale depfile before running so action produces a fresh one.
                if os.path.lexists(df_path):
                    os.unlink(df_path)

            ctx = BuildContext(
                root=self.root,
                target=target,
                inputs=in_paths,
                outputs=out_paths,
                depfile=df_path,
            )
            if target.command is not None:
                try:
                    target.command(ctx)
                except Exception as exc:
                    self._cleanup_failed_target(norm_outputs, norm_depfile)
                    target_states.pop(name, None)
                    self._save_state(state)
                    raise ActionFailedError(f"Action failed for target {name!r}: {exc}") from exc

            # Verify outputs and persist to CAS
            outputs_meta = {}
            try:
                for rel_out in sorted(norm_outputs):
                    _, out_path = validate_rel_path(self.root, rel_out, allow_symlink_leaf=False)
                    if not os.path.lexists(out_path) or os.path.islink(out_path) or not out_path.is_file():
                        raise ActionFailedError(
                            f"Target {name!r} did not produce declared output {rel_out!r}"
                        )
                    data = out_path.read_bytes()
                    blob_digest = self.store.put(data)
                    mode = stat.S_IMODE(os.stat(out_path).st_mode)
                    outputs_meta[rel_out] = {
                        "digest": blob_digest,
                        "mode": mode,
                        "file_digest": digest_path(self.root, rel_out),
                    }

                # Replace discovered deps strictly with the new depfile's set
                discovered: dict[str, str] = {}
                if df_path is not None and df_path.is_file():
                    for dep_rel in parse_depfile(df_path.read_text(encoding="utf-8"), root=self.root):
                        if dep_rel not in norm_outputs:
                            discovered[dep_rel] = digest_path(self.root, dep_rel)
            except Exception:
                self._cleanup_failed_target(norm_outputs, norm_depfile)
                target_states.pop(name, None)
                self._save_state(state)
                raise

            # Prune any outputs previously owned by this target that were removed from target.outputs
            for old_out in sorted(prev_outputs):
                if old_out not in outputs_meta and old_out not in claimed_outputs:
                    if self._remove_rel_file(old_out):
                        pruned.append(old_out)

            # Recompute action key with the freshly discovered deps so next build matches cleanly
            final_action_key = self._compute_action_key(target, input_digests, dep_digests, discovered)
            target_states[name] = {
                "action_key": final_action_key,
                "outputs": outputs_meta,
                "discovered_deps": discovered,
            }
            self._save_state(state)
            out_map = {k: v["digest"] for k, v in outputs_meta.items()}
            dep_output_digests[name] = out_map
            results[name] = ActionResult(name, "executed", final_action_key, out_map)
            executed.append(name)

        # Prune orphaned outputs from targets removed from the graph
        if targets is None and prune_orphans:
            orphans = [tname for tname in sorted(target_states) if tname not in self._targets]
            for tname in orphans:
                meta = target_states.pop(tname)
                for old_out in sorted(meta.get("outputs", {})):
                    if old_out not in claimed_outputs:
                        if self._remove_rel_file(old_out):
                            pruned.append(old_out)
                old_df = meta.get("depfile")
                if old_df and self._remove_rel_file(old_df):
                    pruned.append(old_df)

        self._save_state(state)
        return BuildResult(actions=results, executed=executed, cached=cached, restored=restored, pruned=pruned)

    def clean(self) -> None:
        state = self._load_state()
        for meta in state.get("targets", {}).values():
            for rel_out in meta.get("outputs", {}):
                self._remove_rel_file(rel_out)
        self._save_state({"targets": {}})
EOF
