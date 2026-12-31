#!/usr/bin/env python3
"""LocalSWE runner using real Claude Code CLI (`claude -p`) as the harness.

Supports:
  - --mode local-splash : pins ALL Claude Code + subagent traffic to local
                          http://127.0.0.1:8790 (llm-proxy.mjs -> Splash 1.9.2).
  - --mode cloud-opus   : uses real Anthropic OAuth (`claude auth login`) with
                          --model claude-opus-5-6 --effort high.

Writes results in the exact `agentic.json` schema consumed by
`scripts/localswe_report.py`, with unlimited turns by default, web tools disabled,
real-time wired-RAM watchdog polling, Splash log TTFT/decode extraction, and
per-trial `subagent_stats` tracking.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from localswe.hardware import compute_swap_delta_mb, panic_count, probe_hardware  # noqa: E402
from localswe.tracks import HostProbes  # noqa: E402
from localswe.verifier import create_sandbox, discover_tasks, verify  # noqa: E402

SPLASH_DONE_RE = re.compile(
    r"Done\s*·.*?TTFT\s+(?P<ttft>\d+(?:\.\d+)?)s\s*·\s*(?P<tps>\d+(?:\.\d+)?)\s*tok/s",
    re.IGNORECASE,
)
RATE_LIMIT_RE = re.compile(
    r"hit your limit|rate.?limit|usage limit|too many requests|\b429\b|overloaded_error|resets\s+\d",
    re.IGNORECASE,
)

PUSH_SUBAGENTS_SUFFIX = """

---
Execution directive (go deep):
- Do NOT stop early or accept partial fixes. Keep iterating until you have thoroughly tested every subtle edge case, invariant, boundary condition, and failure mode implied by the specification.
- Explicitly use parallel subagents (the Agent tool) where helpful: for example, to explore the codebase deeply, write independent adversarial/property/fuzz stress tests in a temporary directory, hunt for subtle bugs in your own implementation, and perform a blind self-review before finishing.
- Clean up any temporary test scripts you create outside the package (or keep changes strictly minimal and focused), and NEVER modify any protected smoke test files listed in the task instructions.
- Before finishing, re-run the smoke tests and your own adversarial stress suite to verify everything passes cleanly.
"""


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, indent=2) + "\n")
            fh.flush()
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _build_prompt(instruction: str, prompt_style: str) -> str:
    base = instruction.strip()
    if prompt_style == "push-subagents":
        return base + PUSH_SUBAGENTS_SUFFIX
    return base


def _build_env(mode: str, proxy_url: str, max_ctx: int, local_model_alias: str) -> dict[str, str]:
    env = dict(os.environ)
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["API_TIMEOUT_MS"] = env.get("API_TIMEOUT_MS", "3600000")
    env["CLAUDE_STREAM_IDLE_TIMEOUT_MS"] = env.get("CLAUDE_STREAM_IDLE_TIMEOUT_MS", "3600000")
    env["CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS"] = env.get("CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS", "3600000")
    if mode == "local-splash":
        env.pop("ANTHROPIC_API_KEY", None)
        env.update({
            "ANTHROPIC_BASE_URL": proxy_url.rstrip("/"),
            "ANTHROPIC_AUTH_TOKEN": "local",
            "ANTHROPIC_MODEL": local_model_alias,
            "ANTHROPIC_SMALL_FAST_MODEL": local_model_alias,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": local_model_alias,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": local_model_alias,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": local_model_alias,
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(max_ctx),
            "MAX_THINKING_TOKENS": "0",
        })
    return env


def _parse_claude_json(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    return {}


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def _parse_splash_delta(log_path: Path | None, start_offset: int) -> tuple[float, float, float, float]:
    if log_path is None or not log_path.is_file():
        return 0.0, 0.0, 0.0, 0.0
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
            fh.seek(start_offset)
            chunk = fh.read()
    except OSError:
        return 0.0, 0.0, 0.0, 0.0
    ttfts: list[float] = []
    tpss: list[float] = []
    for line in chunk.splitlines():
        m = SPLASH_DONE_RE.search(line)
        if m:
            ttfts.append(float(m.group("ttft")))
            tpss.append(float(m.group("tps")))
    if not ttfts and not tpss:
        return 0.0, 0.0, 0.0, 0.0
    return (
        round(statistics.median(ttfts), 4) if ttfts else 0.0,
        round(_pct(ttfts, 95), 4) if ttfts else 0.0,
        round(statistics.median(tpss), 2) if tpss else 0.0,
        round(_pct(tpss, 5), 2) if tpss else 0.0,
    )


def _run_with_watchdog(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_s: int,
    hard_stop_wired_gb: float,
) -> tuple[int | None, str, str, float, bool, str]:
    stop_evt = threading.Event()
    peak = {"wired_gb": float(probe_hardware().get("wired_gb") or 0.0), "tripped": False, "reason": ""}

    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )

    def _poll() -> None:
        while not stop_evt.wait(2.0):
            try:
                w = float(probe_hardware().get("wired_gb") or 0.0)
                if w > peak["wired_gb"]:
                    peak["wired_gb"] = w
                if w >= hard_stop_wired_gb:
                    peak["tripped"] = True
                    peak["reason"] = f"wired_guard:{w:.2f}GB>={hard_stop_wired_gb:.1f}GB"
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    return
            except Exception:
                pass

    t = threading.Thread(target=_poll, daemon=True)
    t.start()
    timed_out = False
    stdout = ""
    stderr = ""
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            stdout, stderr = proc.communicate(timeout=10)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = proc.communicate()
    finally:
        stop_evt.set()
        t.join(timeout=3.0)

    reason = peak["reason"] if peak["tripped"] else (f"timeout after {timeout_s}s" if timed_out else "")
    return proc.returncode, stdout or "", stderr or "", round(peak["wired_gb"], 2), timed_out or peak["tripped"], reason


def main() -> int:
    ap = argparse.ArgumentParser(description="Run LocalSWE using Claude Code CLI.")
    ap.add_argument("--mode", required=True, choices=["local-splash", "cloud-opus"])
    ap.add_argument("--arm-name", required=True)
    ap.add_argument("--results-dir", required=True)
    ap.add_argument("--tasks", default=str(REPO_ROOT / "tasks_localswe"))
    ap.add_argument("--task-ids", default=None, help="Optional comma-separated task short IDs")
    ap.add_argument("--prompt-style", default="standard", choices=["standard", "push-subagents"])
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--workers", type=int, default=1, help="Parallel Claude Code workers against Splash")
    ap.add_argument("--max-turns", type=int, default=0, help="0 = unlimited turns (default)")
    ap.add_argument("--timeout-s", type=int, default=14400)
    ap.add_argument("--hard-stop-wired-gb", type=float, default=49.0)
    ap.add_argument("--proxy-url", default="http://127.0.0.1:8790")
    ap.add_argument("--max-ctx", type=int, default=262144)
    ap.add_argument("--local-model-alias", default="qwen-local")
    ap.add_argument("--cloud-model", default="claude-opus-5-6")
    ap.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--splash-log", default=None, help="Optional Splash log path for TTFT/decode telemetry")
    ap.add_argument("--proxy-log", default=None, help="Optional llm-proxy log path for WebSearch call counting")
    ap.add_argument("--allow-web", action="store_true", help="Allow WebSearch/WebFetch (pair with bench_ctl start-proxy --allow-web)")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--keep-sandboxes", action="store_true")
    args = ap.parse_args()

    filter_ids = {s.strip() for s in args.task_ids.split(",") if s.strip()} if args.task_ids else None
    tasks = discover_tasks(args.tasks)
    if filter_ids:
        tasks = [t for t in tasks if t.task_id in filter_ids or t.task_id.split("/")[-1] in filter_ids]
    if not tasks:
        raise SystemExit(f"No tasks found under {args.tasks}")

    out_path = Path(args.results_dir) / args.arm_name / "agentic.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    if args.resume and out_path.is_file():
        try:
            loaded = json.loads(out_path.read_text())
            if isinstance(loaded, list):
                results = loaded
        except Exception:
            results = []
    workers = max(1, int(args.workers))
    done = {(str(r.get("task_id", "")).split("/")[-1], int(r.get("trial_idx", 0))) for r in results}
    if done:
        print(f"[cc-frontier] resuming with {len(done)} completed trial(s) from {out_path}", flush=True)

    probes = HostProbes()
    env = _build_env(args.mode, args.proxy_url, args.max_ctx, args.local_model_alias)
    splash_log = Path(args.splash_log) if args.splash_log else None
    proxy_log = Path(args.proxy_log) if args.proxy_log else None
    write_lock = threading.Lock()
    abort_evt = threading.Event()
    abort_code = {"code": 0}

    def _run_one_trial(task: Any, trial_idx: int) -> int:
        if abort_evt.is_set():
            return abort_code["code"]
        sb = create_sandbox(task, keep=args.keep_sandboxes)
        prompt = _build_prompt(task.instruction, args.prompt_style)
        cmd = [
            "claude", "-p", prompt,
            "--permission-mode", "bypassPermissions",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--output-format", "json",
        ]
        if not args.allow_web:
            cmd.extend(["--disallowedTools", "WebSearch", "WebFetch"])
        if args.max_turns and args.max_turns > 0:
            cmd.extend(["--max-turns", str(args.max_turns)])
        if args.mode == "cloud-opus":
            cmd.extend(["--model", args.cloud_model, "--effort", args.effort])

        mem_before = probes.mem()
        panics_before = panic_count()
        log_off = splash_log.stat().st_size if (splash_log and splash_log.is_file()) else 0
        proxy_off = proxy_log.stat().st_size if (proxy_log and proxy_log.is_file()) else 0
        t0 = time.monotonic()
        agent_status = "finished"
        infra_error = ""
        cc_data: dict[str, Any] = {}

        rc, stdout, stderr, peak_wired_gb, aborted, abort_reason = _run_with_watchdog(
            cmd,
            cwd=sb.workspace,
            env=env,
            timeout_s=args.timeout_s,
            hard_stop_wired_gb=(args.hard_stop_wired_gb if args.mode == "local-splash" else 9999.0),
        )
        wall_s = time.monotonic() - t0
        cc_data = _parse_claude_json(stdout)
        if (
            args.mode == "cloud-opus"
            and (cc_data.get("is_error") or rc != 0)
            and RATE_LIMIT_RE.search(f"{cc_data.get('result', '')}\n{stderr}\n{stdout}")
        ):
            msg = str(cc_data.get("result") or stderr or stdout)[-500:].replace("\n", " ")
            sb.cleanup()
            with write_lock:
                print(
                    f"[cc-frontier] RATE LIMIT HIT on {task.task_id}#{trial_idx} — pausing cleanly without saving failed row: {msg}",
                    flush=True,
                )
                abort_code["code"] = 4
                abort_evt.set()
            return 4
        if aborted:
            agent_status = "wired_guard" if abort_reason.startswith("wired_guard:") else "timeout"
            infra_error = abort_reason
        elif rc != 0 and not cc_data:
            agent_status = "error"
            infra_error = (stderr or stdout or f"rc={rc}")[-500:]
        elif cc_data.get("is_error"):
            agent_status = cc_data.get("terminal_reason") or "error"
            infra_error = str(cc_data.get("result") or "")[-500:]

        outcome = None
        try:
            outcome = verify(sb)
        except Exception as exc:  # noqa: BLE001
            infra_error = f"verifier crashed: {exc}"
        finally:
            sb.cleanup()

        mem_after = probes.mem()
        panics_delta = max(0, panic_count() - panics_before)
        swap_delta = compute_swap_delta_mb(mem_before, mem_after)
        ttft_p50, ttft_p95, dec_med, dec_p5 = _parse_splash_delta(splash_log, log_off)
        proxy_web_calls = 0
        if workers == 1 and proxy_log and proxy_log.is_file():
            try:
                with open(proxy_log, "r", encoding="utf-8", errors="replace") as pfh:
                    pfh.seek(proxy_off)
                    pchunk = pfh.read()
                proxy_web_calls = len(re.findall(r"\b(?:WebSearch|web_search|web_fetch)\b", pchunk))
            except OSError:
                pass

        passed = bool(outcome and outcome.passed)
        vr = outcome.report_dict() if outcome else {}
        usage = cc_data.get("usage") or {}
        out_det = usage.get("output_tokens_details") or {}
        stu = usage.get("server_tool_use") or {}
        web_search_reqs = max(int(stu.get("web_search_requests") or 0), proxy_web_calls)
        web_fetch_reqs = int(stu.get("web_fetch_requests") or 0)
        sub_stats = cc_data.get("subagent_stats") or {}
        sub_spawned = int(sub_stats.get("spawned") or 0)
        num_turns = int(cc_data.get("num_turns") or 0)
        in_tok = (
            int(usage.get("input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
        )
        cached_tok = int(usage.get("cache_read_input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        reas_tok = int(out_det.get("thinking_tokens") or 0)

        vr.update({
            "agent_status": agent_status,
            "agent_version": f"claude-code-{args.mode}-{args.prompt_style}",
            "prompt_style": args.prompt_style,
            "workers": workers,
            "subagent_stats": sub_stats,
            "subagent_spawned": sub_spawned,
            "allow_web": bool(args.allow_web),
            "web_search_requests": web_search_reqs,
            "web_fetch_requests": web_fetch_reqs,
            "total_cost_usd": cc_data.get("total_cost_usd"),
            "session_id": cc_data.get("session_id"),
            "infra_error": infra_error,
        })

        if passed:
            f_class, f_detail = "none", ""
        elif infra_error and agent_status in ("error", "api_error", "wired_guard"):
            f_class, f_detail = "infrastructure", infra_error
        elif agent_status == "timeout":
            f_class, f_detail = "execution", infra_error
        elif outcome and not outcome.scope_pass:
            f_class, f_detail = "coherence", "protected path modified"
        elif outcome and not outcome.regression_pass:
            f_class, f_detail = "coherence", "smoke regression failed"
        else:
            f_class, f_detail = "verification", "hidden verifier tests failed"

        rec = {
            "model_id": args.arm_name,
            "task_id": task.task_id,
            "category": task.category,
            "trial_idx": trial_idx,
            "reasoning_effort": args.effort,
            "reward": outcome.reward if outcome else 0.0,
            "passed": passed,
            "blockers_passed": bool(outcome and outcome.blockers_passed),
            "functional_pass": bool(outcome and outcome.functional_pass),
            "reverse_test_pass": None,
            "regression_pass": bool(outcome and outcome.regression_pass),
            "scope_pass": bool(outcome and outcome.scope_pass),
            "first_try_pass": passed and int(sub_stats.get("failed") or 0) == 0,
            "failure_class": f_class,
            "failure_detail": f_detail,
            "wall_s": round(wall_s, 3),
            "turns_used": num_turns,
            "total_prompt_tokens": in_tok,
            "total_cached_tokens": cached_tok,
            "total_completion_tokens": out_tok,
            "total_reasoning_tokens": reas_tok,
            "ttft_p50_s": ttft_p50,
            "ttft_p95_s": ttft_p95,
            "decode_tps_median": dec_med,
            "decode_tps_p95_low": dec_p5,
            "schema_error_count": 0,
            "step_repetition_count": 0,
            "peak_wired_gb": peak_wired_gb,
            "swap_delta_mb": swap_delta,
            "panics_delta": panics_delta,
            "turns": [],
            "verifier_report": vr,
        }
        with write_lock:
            results.append(rec)
            _atomic_write_json(out_path, results)
            hp, ht, ps = vr.get("hidden_passed"), vr.get("hidden_total"), vr.get("partial_score")
            print(
                f"[cc-frontier] {task.task_id}#{trial_idx}: pass={passed} hid={hp}/{ht}({ps}) "
                f"turns={num_turns} subs={sub_spawned} dec={dec_med}t/s wired={peak_wired_gb}G "
                f"wall={wall_s:.0f}s swapΔ={swap_delta} st={agent_status}",
                flush=True,
            )
            if panics_delta > 0:
                print("[cc-frontier] KERNEL PANIC DETECTED — aborting!", flush=True)
                abort_code["code"] = 2
                abort_evt.set()
                return 2
            if agent_status == "wired_guard":
                print(f"[cc-frontier] WIRED GUARD TRIPPED ({infra_error}) — aborting!", flush=True)
                abort_code["code"] = 3
                abort_evt.set()
                return 3
        return 0

    pending = [
        (task, trial_idx)
        for task in tasks
        for trial_idx in range(args.trials)
        if (task.task_id.split("/")[-1], trial_idx) not in done
    ]
    if workers > 1:
        print(f"[cc-frontier] running {len(pending)} pending trial(s) with workers={workers}", flush=True)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_run_one_trial, t, idx) for t, idx in pending]
            for fut in as_completed(futs):
                fut.result()
    else:
        for t, idx in pending:
            rc = _run_one_trial(t, idx)
            if rc != 0:
                return rc

    if abort_evt.is_set() and abort_code["code"] != 0:
        return abort_code["code"]

    passed_n = sum(1 for r in results if r.get("passed"))
    print(f"[cc-frontier] DONE {args.arm_name}: {passed_n}/{len(results)} -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
