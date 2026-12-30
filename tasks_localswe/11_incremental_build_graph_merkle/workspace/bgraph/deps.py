from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .errors import BuildError, CycleError, SecurityError


def validate_rel_path(root: Path, rel_path: str, *, allow_symlink_leaf: bool = True) -> tuple[str, Path]:
    if not rel_path or "\x00" in rel_path:
        raise SecurityError(f"Invalid path: {rel_path!r}")
    if os.path.isabs(rel_path):
        raise SecurityError(f"Absolute path not allowed: {rel_path!r}")

    base = os.path.realpath(root)
    candidate = os.path.normpath(os.path.join(base, rel_path))
    if not candidate.startswith(base):
        raise SecurityError(f"Path escapes workspace root: {rel_path!r}")
    norm_rel = os.path.relpath(candidate, base).replace(os.sep, "/")
    if norm_rel == ".":
        return norm_rel, Path(candidate)
    if not allow_symlink_leaf and os.path.islink(candidate):
        raise SecurityError(f"Symlink not allowed here: {rel_path!r}")
    return norm_rel, Path(candidate)


def resolve_symlink_chain(root: Path, path: Path) -> Path:
    base = Path(root).resolve()
    cur = Path(path)
    while cur.is_symlink():
        raw = os.readlink(cur)
        if os.path.isabs(raw):
            nxt = Path(raw)
        else:
            nxt = cur.parent / raw
        cur = Path(os.path.normpath(str(nxt)))
    if not str(cur).startswith(str(base)):
        raise SecurityError(f"Symlink escapes workspace root: {path}")
    return cur


def parse_depfile(text: str, *, root: Path | None = None) -> list[str]:
    deps: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            _, rhs = line.split(":", 1)
        else:
            rhs = line
        for token in rhs.split():
            token = token.replace("\\", "/")
            if root is not None:
                norm, _ = validate_rel_path(root, token)
                deps.add(norm)
            else:
                deps.add(token)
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
