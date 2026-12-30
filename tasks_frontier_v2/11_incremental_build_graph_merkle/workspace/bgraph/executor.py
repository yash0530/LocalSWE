from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .deps import parse_depfile, topo_sort, validate_rel_path
from .digest import digest_mapping, digest_path
from .errors import ActionFailedError, BuildError
from .store import ContentStore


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
        self.root = Path(root).resolve()
        self.store = ContentStore(Path(cache_dir).resolve() if cache_dir is not None else self.root / ".bgraph")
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

    def _validate_graph(self, order: Sequence[str]) -> None:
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

    def _load_state(self) -> dict[str, Any]:
        return self.store.load_json(self.STATE_FILE, default={"targets": {}})

    def _save_state(self, state: dict[str, Any]) -> None:
        self.store.save_json(self.STATE_FILE, state)

    def _compute_action_key(
        self,
        target: Target,
        input_digests: dict[str, str],
        dep_digests: dict[str, str],
    ) -> str:
        return digest_mapping(
            {
                "name": target.name,
                "outputs": ",".join(sorted(target.outputs)),
                "params": digest_mapping(target.params),
                "env": digest_mapping(target.env),
                "inputs": digest_mapping(input_digests),
                "deps": digest_mapping(dep_digests),
            },
            tag=b"ACTION",
        )

    def _write_output_from_cas(self, rel_path: str, blob_digest: str, mode: int) -> None:
        _, out_path = validate_rel_path(self.root, rel_path, allow_symlink_leaf=False)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        data = self.store.get(blob_digest)
        out_path.write_bytes(data)

    def _remove_rel_file(self, rel_path: str) -> bool:
        p = self.root / rel_path
        if os.path.lexists(p) and (p.is_file() or p.is_symlink()):
            p.unlink()
            return True
        return False

    def build(self, targets: Sequence[str] | None = None, *, prune_orphans: bool = True) -> BuildResult:
        order = topo_sort(self._targets, targets)
        self._validate_graph(order)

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
            action_key = self._compute_action_key(target, input_digests, dep_digests)

            prev = target_states.get(name)
            prev_discovered: dict[str, str] = dict(prev.get("discovered_deps", {})) if prev else {}

            # Check cache hit
            if prev and prev.get("action_key") == action_key:
                outputs_meta: dict[str, dict[str, Any]] = prev.get("outputs", {})
                if set(outputs_meta.keys()) == set(norm_outputs):
                    cas_ok = all(self.store.exists(meta["digest"]) for meta in outputs_meta.values())
                    if cas_ok:
                        on_disk_ok = True
                        for rel_out, meta in outputs_meta.items():
                            out_path = self.root / rel_out
                            if not out_path.is_file():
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
                        for rel_out, meta in outputs_meta.items():
                            self._write_output_from_cas(rel_out, meta["digest"], meta.get("mode", 0o644))
                        out_map = {k: v["digest"] for k, v in outputs_meta.items()}
                        dep_output_digests[name] = out_map
                        results[name] = ActionResult(name, "restored", action_key, out_map)
                        restored.append(name)
                        continue

            # Execute action
            in_paths = tuple(self.root / p for p in norm_inputs)
            out_paths = tuple(self.root / p for p in norm_outputs)
            df_path = self.root / norm_depfile if norm_depfile is not None else None
            for op in out_paths:
                op.parent.mkdir(parents=True, exist_ok=True)
            if df_path is not None:
                df_path.parent.mkdir(parents=True, exist_ok=True)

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
                    raise ActionFailedError(f"Action failed for target {name!r}: {exc}") from exc

            outputs_meta = {}
            for rel_out in sorted(norm_outputs):
                out_path = self.root / rel_out
                if not out_path.is_file():
                    raise ActionFailedError(f"Target {name!r} did not produce declared output {rel_out!r}")
                data = out_path.read_bytes()
                blob_digest = self.store.put(data)
                mode = stat.S_IMODE(os.stat(out_path).st_mode)
                outputs_meta[rel_out] = {
                    "digest": blob_digest,
                    "mode": mode,
                    "file_digest": digest_path(self.root, rel_out),
                }

            # Merge newly discovered deps
            discovered = dict(prev_discovered)
            if df_path is not None and df_path.is_file():
                for dep_rel in parse_depfile(df_path.read_text(encoding="utf-8"), root=self.root):
                    if dep_rel not in norm_outputs:
                        discovered[dep_rel] = digest_path(self.root, dep_rel)

            target_states[name] = {
                "action_key": action_key,
                "outputs": outputs_meta,
                "discovered_deps": discovered,
            }
            out_map = {k: v["digest"] for k, v in outputs_meta.items()}
            dep_output_digests[name] = out_map
            results[name] = ActionResult(name, "executed", action_key, out_map)
            executed.append(name)

        self._save_state(state)
        return BuildResult(actions=results, executed=executed, cached=cached, restored=restored, pruned=pruned)

    def clean(self) -> None:
        state = self._load_state()
        for meta in state.get("targets", {}).values():
            for rel_out in meta.get("outputs", {}):
                self._remove_rel_file(rel_out)
        self._save_state({"targets": {}})
