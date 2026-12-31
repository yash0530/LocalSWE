#!/usr/bin/env python3
"""LocalSWE statistical report generator.

Uses statistically sound task-clustered inference (no trial pseudoreplication):
  - Strict Pass@1 with task-clustered bootstrap 95% CI (B=10,000)
  - Pass^2 (both trials pass), Pass@2 (at least one passes)
  - Raw Mean Partial Score AND NOP-normalized Partial Gain (s - s_nop) / (1 - s_nop)
  - Paired task-level exact two-sided sign test + task-clustered bootstrap Δ CIs
  - 5-pillar breakdown & quantization failure-mode taxonomy
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

PILLARS: dict[str, list[str]] = {
    "Distributed & DB": [
        "01_raft_log_replication_safety",
        "02_mvcc_ssi_transaction_manager",
        "13_gossip_swim_membership_quorum",
        "15_sql_query_engine_correl_agg",
        "25_distributed_rate_limiter_clock_skew",
    ],
    "Compilers, PL & VMs": [
        "03_type_inference_hm_let_poly",
        "04_bplus_tree_crash_wal",
        "10_bytecode_vm_gc_closures",
        "14_ssa_ir_optimizer_regalloc",
        "16_wasm_subset_validator_interp",
    ],
    "Automata & Protocols": [
        "05_regex_engine_linear_time",
        "06_http2_hpack_stream_mux",
        "17_tls13_record_hkdf_handshake",
        "23_lockfree_binary_wire_protocol_fuzzer",
        "09_git_three_way_merge_rename",
    ],
    "Reasoning & Optim.": [
        "07_sat_cdcl_solver",
        "08_async_work_stealing_dag_executor",
        "11_incremental_build_graph_merkle",
        "12_crdt_distributed_text_cursor",
        "18_min_cost_max_flow_scheduler",
        "24_dependency_sat_version_solver",
    ],
    "Large-Repo & Security": [
        "19_large_repo_billing_ledger_audit",
        "20_large_repo_event_broker_replay",
        "21_sandbox_policy_parser_differential",
        "22_forensic_corrupt_git_sqlite_pack",
    ],
}

# Exact verified pristine (NOP) baselines from LocalSWE master gate.
NOP_BASELINE: dict[str, float] = {
    "01_raft_log_replication_safety": 0 / 10,
    "02_mvcc_ssi_transaction_manager": 3 / 12,
    "03_type_inference_hm_let_poly": 34 / 71,
    "04_bplus_tree_crash_wal": 20 / 62,
    "05_regex_engine_linear_time": 81 / 92,
    "06_http2_hpack_stream_mux": 1 / 15,
    "07_sat_cdcl_solver": 7 / 14,
    "08_async_work_stealing_dag_executor": 4 / 15,
    "09_git_three_way_merge_rename": 8 / 36,
    "10_bytecode_vm_gc_closures": 6 / 40,
    "11_incremental_build_graph_merkle": 1 / 14,
    "12_crdt_distributed_text_cursor": 3 / 12,
    "13_gossip_swim_membership_quorum": 2 / 15,
    "14_ssa_ir_optimizer_regalloc": 1 / 13,
    "15_sql_query_engine_correl_agg": 16 / 123,
    "16_wasm_subset_validator_interp": 18 / 60,
    "17_tls13_record_hkdf_handshake": 9 / 35,
    "18_min_cost_max_flow_scheduler": 14 / 46,
    "19_large_repo_billing_ledger_audit": 9 / 42,
    "20_large_repo_event_broker_replay": 11 / 39,
    "21_sandbox_policy_parser_differential": 26 / 92,
    "22_forensic_corrupt_git_sqlite_pack": 5 / 30,
    "23_lockfree_binary_wire_protocol_fuzzer": 24 / 60,
    "24_dependency_sat_version_solver": 25 / 53,
    "25_distributed_rate_limiter_clock_skew": 12 / 88,
}

TASK_TO_PILLAR = {tid: pillar for pillar, tids in PILLARS.items() for tid in tids}


def short_tid(task_id: str) -> str:
    return task_id.split("/")[-1]


def partial_score_of(row: dict[str, Any]) -> float:
    vr = row.get("verifier_report") or {}
    ps = vr.get("partial_score")
    if isinstance(ps, (int, float)):
        return max(0.0, min(1.0, float(ps)))
    hp, ht = vr.get("hidden_passed"), vr.get("hidden_total")
    if isinstance(hp, (int, float)) and isinstance(ht, (int, float)) and ht > 0:
        return max(0.0, min(1.0, float(hp) / float(ht)))
    return 1.0 if row.get("passed") else 0.0


def norm_gain_of(row: dict[str, Any]) -> float:
    s = partial_score_of(row)
    nop = NOP_BASELINE.get(short_tid(row["task_id"]), 0.0)
    if nop >= 1.0:
        return 1.0 if s >= 1.0 else 0.0
    return (s - nop) / (1.0 - nop)


def cluster_bootstrap_ci(task_vals: list[float], b: int = 10_000, seed: int = 20261230) -> tuple[float, float]:
    n = len(task_vals)
    if n == 0:
        return 0.0, 0.0
    rng = random.Random(seed)
    boot = sorted(
        sum(task_vals[rng.randrange(n)] for _ in range(n)) / n * 100.0
        for _ in range(b)
    )
    return boot[int(0.025 * b)], boot[int(0.975 * b)]


def summarize_arm(name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    passed = [r for r in rows if r.get("passed")]
    by_task: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_task.setdefault(short_tid(r["task_id"]), []).append(r)

    task_pass_means = [statistics.mean(1.0 if r.get("passed") else 0.0 for r in rs) for rs in by_task.values()]
    ci_lo, ci_hi = cluster_bootstrap_ci(task_pass_means)
    n_tasks = len(by_task)
    max_trials_per_task = max((len(rs) for rs in by_task.values()), default=0)
    pass2_n = sum(1 for rs in by_task.values() if len(rs) >= 2 and all(r.get("passed") for r in rs))
    pass_at2_n = sum(1 for rs in by_task.values() if any(r.get("passed") for r in rs))
    pass2_pct = round(pass2_n / max(1, n_tasks) * 100.0, 1) if max_trials_per_task >= 2 else None
    pass_at2_pct = round(pass_at2_n / max(1, n_tasks) * 100.0, 1) if max_trials_per_task >= 2 else None
    partials = [partial_score_of(r) for r in rows]
    gains = [norm_gain_of(r) for r in rows]
    wall_h = sum(float(r.get("wall_s") or 0.0) for r in rows) / 3600.0
    tps_vals = [float(r["decode_tps_median"]) for r in rows if r.get("decode_tps_median")]
    comp_p = [int(r["total_completion_tokens"]) for r in passed if r.get("total_completion_tokens")]
    reas_all = [int(r["total_reasoning_tokens"]) for r in rows if r.get("total_reasoning_tokens") is not None]
    turns_all = [int(r.get("turns_used") or 0) for r in rows]
    f_classes = Counter(r.get("failure_class") or "unknown" for r in rows if not r.get("passed"))
    statuses = Counter((r.get("verifier_report") or {}).get("agent_status", "unknown") for r in rows if not r.get("passed"))
    schema_errs = sum(int(r.get("schema_error_count") or 0) for r in rows)
    step_reps = sum(int(r.get("step_repetition_count") or 0) for r in rows)
    len_trunc = sum(int((r.get("verifier_report") or {}).get("length_truncations") or 0) for r in rows)
    max_wired = max((float(r.get("peak_wired_gb") or 0.0) for r in rows), default=0.0)
    max_swap = max((float(r.get("swap_delta_mb") or 0.0) for r in rows), default=0.0)
    panics = sum(int(r.get("panics_delta") or 0) for r in rows)
    subs_vals = [int((r.get("verifier_report") or {}).get("subagent_spawned") or 0) for r in rows]
    mean_subs = round(statistics.mean(subs_vals), 2) if subs_vals else 0.0
    web_vals = [
        int((r.get("verifier_report") or {}).get("web_search_requests") or 0)
        + int((r.get("verifier_report") or {}).get("web_fetch_requests") or 0)
        for r in rows
    ]
    web_calls_mean = round(statistics.mean(web_vals), 2) if web_vals else 0.0

    pillar_scores: dict[str, dict[str, Any]] = {}
    for pillar in PILLARS:
        prows = [r for r in rows if TASK_TO_PILLAR.get(short_tid(r["task_id"])) == pillar]
        if prows:
            pp = sum(1 for r in prows if r.get("passed"))
            pillar_scores[pillar] = {
                "passed": pp,
                "total": len(prows),
                "pass1_pct": round(pp / len(prows) * 100.0, 1),
                "mean_partial_pct": round(statistics.mean(partial_score_of(r) for r in prows) * 100.0, 1),
                "norm_gain_pct": round(statistics.mean(norm_gain_of(r) for r in prows) * 100.0, 1),
            }

    return {
        "arm": name,
        "trials": n,
        "tasks": n_tasks,
        "passed": len(passed),
        "pass1_pct": round(len(passed) / max(1, n) * 100.0, 1),
        "pass1_ci95": [round(ci_lo, 1), round(ci_hi, 1)],
        "pass2_pct": pass2_pct,
        "pass_at2_pct": pass_at2_pct,
        "mean_partial_pct": round(statistics.mean(partials) * 100.0, 1) if partials else 0.0,
        "norm_gain_pct": round(statistics.mean(gains) * 100.0, 1) if gains else 0.0,
        "wall_h": round(wall_h, 2),
        "solved_per_hr": round(len(passed) / wall_h, 2) if wall_h > 0 else 0.0,
        "decode_tps_med": round(statistics.median(tps_vals), 1) if tps_vals else 0.0,
        "med_turns": round(statistics.median(turns_all), 1) if turns_all else 0.0,
        "med_comp_tok_passed": int(statistics.median(comp_p)) if comp_p else 0,
        "med_reasoning_tok_all": int(statistics.median(reas_all)) if reas_all else 0,
        "schema_errors": schema_errs,
        "step_repetitions": step_reps,
        "length_truncations": len_trunc,
        "failure_classes": dict(f_classes),
        "fail_statuses": dict(statuses),
        "peak_wired_gb": round(max_wired, 2),
        "max_swap_mb": round(max_swap, 1),
        "panics": panics,
        "mean_subs": mean_subs,
        "web_calls_mean": web_calls_mean,
        "pillars": pillar_scores,
        "_by_task": by_task,
    }


def paired_task_tests(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    ta, tb = a["_by_task"], b["_by_task"]
    common_tasks = sorted(set(ta) & set(tb))
    a_wins = b_wins = 0
    bin_diffs: list[float] = []
    gain_diffs: list[float] = []

    for t in common_tasks:
        pa = statistics.mean(1.0 if r.get("passed") else 0.0 for r in ta[t])
        pb = statistics.mean(1.0 if r.get("passed") else 0.0 for r in tb[t])
        ga = statistics.mean(norm_gain_of(r) for r in ta[t])
        gb = statistics.mean(norm_gain_of(r) for r in tb[t])
        bin_diffs.append(pa - pb)
        gain_diffs.append(ga - gb)
        if pa > pb:
            a_wins += 1
        elif pb > pa:
            b_wins += 1

    # Exact two-sided task-level sign test (zero trial pseudoreplication, order-invariant)
    nd = a_wins + b_wins
    if nd == 0:
        sign_p = 1.0
    else:
        km = min(a_wins, b_wins)
        sign_p = min(1.0, 2.0 * sum(math.comb(nd, i) * (0.5 ** nd) for i in range(km + 1)))

    b_lo, b_hi = cluster_bootstrap_ci(bin_diffs)
    g_lo, g_hi = cluster_bootstrap_ci(gain_diffs, seed=20261231)

    return {
        "a": a["arm"],
        "b": b["arm"],
        "paired_tasks": len(common_tasks),
        "a_wins": a_wins,
        "b_wins": b_wins,
        "ties": len(common_tasks) - nd,
        "task_sign_p": round(sign_p, 4),
        "pass1_delta_pts": round(statistics.mean(bin_diffs) * 100.0, 1) if bin_diffs else 0.0,
        "pass1_delta_ci95": [round(b_lo, 1), round(b_hi, 1)],
        "norm_gain_delta_pts": round(statistics.mean(gain_diffs) * 100.0, 1) if gain_diffs else 0.0,
        "norm_gain_delta_ci95": [round(g_lo, 1), round(g_hi, 1)],
    }


def render_markdown(summaries: list[dict[str, Any]], pairs: list[dict[str, Any]]) -> str:
    show_subs = any(s.get("mean_subs", 0) > 0 for s in summaries)
    show_web = any(s.get("web_calls_mean", 0) > 0 for s in summaries)
    show_schema = any(s.get("schema_errors", 0) > 0 for s in summaries)
    lines = [
        "# LocalSWE Leaderboard",
        "",
        "| Arm | Trials | Pass@1 (Cluster CI) | Pass^2 | Pass@2 | Partial | Norm Gain | Decode (t/s) | Solved/Hr | Wall (h) | Med Turns |"
        + (" Subs |" if show_subs else "")
        + (" Web |" if show_web else "")
        + (" Schema Err |" if show_schema else "")
        + " Swap / Panics |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        + (" :---: |" if show_subs else "")
        + (" :---: |" if show_web else "")
        + (" :---: |" if show_schema else "")
        + " :---: |",
    ]
    for s in summaries:
        subs_col = f" {s.get('mean_subs', 0.0):.1f} |" if show_subs else ""
        web_col = f" {s.get('web_calls_mean', 0.0):.1f} |" if show_web else ""
        schema_col = f" {s['schema_errors']} |" if show_schema else ""
        p2 = f"{s['pass2_pct']:.1f}%" if s.get("pass2_pct") is not None else "—"
        pa2 = f"{s['pass_at2_pct']:.1f}%" if s.get("pass_at2_pct") is not None else "—"
        lines.append(
            f"| `{s['arm']}` | {s['trials']} | **{s['pass1_pct']:.1f}%** ({s['passed']}/{s['trials']}) "
            f"`[{s['pass1_ci95'][0]:.1f}, {s['pass1_ci95'][1]:.1f}]` | {p2} | {pa2} "
            f"| {s['mean_partial_pct']:.1f}% | **{s['norm_gain_pct']:.1f}%** | {s['decode_tps_med']:.1f} | {s['solved_per_hr']:.2f} "
            f"| {s['wall_h']:.2f} | {s['med_turns']:.1f} |" + subs_col + web_col + schema_col + f" {s['max_swap_mb']:.0f}MB / {s['panics']} |"
        )
    if pairs:
        lines += [
            "",
            "## Paired Task-Level Significance Tests (Clustered Bootstrap B=10,000 & Exact Sign Test)",
            "",
            "| Comparison (A vs B) | Tasks | A>B / B>A / Tie | Sign p | Pass@1 Δ (95% CI) | Norm Gain Δ (95% CI) |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
        for p in pairs:
            lines.append(
                f"| `{p['a']}` vs `{p['b']}` | {p['paired_tasks']} | {p['a_wins']} / {p['b_wins']} / {p['ties']} "
                f"| `{p['task_sign_p']:.4f}` | {p['pass1_delta_pts']:+.1f} pts `[{p['pass1_delta_ci95'][0]:+.1f}, {p['pass1_delta_ci95'][1]:+.1f}]` "
                f"| {p['norm_gain_delta_pts']:+.1f} pts `[{p['norm_gain_delta_ci95'][0]:+.1f}, {p['norm_gain_delta_ci95'][1]:+.1f}]` |"
            )
    lines += [
        "",
        "## 5-Pillar Breakdown (Pass@1 / Norm Gain)",
        "",
        "| Arm | " + " | ".join(PILLARS.keys()) + " |",
        "| :--- | " + " | ".join(":---:" for _ in PILLARS) + " |",
    ]
    for s in summaries:
        cells = []
        for pil in PILLARS:
            ps = s["pillars"].get(pil)
            cells.append(f"{ps['pass1_pct']:.0f}% / {ps['norm_gain_pct']:.0f}%" if ps else "—")
        lines.append(f"| `{s['arm']}` | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results-dir", required=True)
    ap.add_argument("--arms", default=None)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--md-out", default=None)
    args = ap.parse_args()

    root = Path(args.results_dir)
    if args.arms:
        arm_names = [a.strip() for a in args.arms.split(",") if a.strip()]
    else:
        arm_names = sorted(d.name for d in root.iterdir() if d.is_dir() and (d / "agentic.json").exists())

    summaries: list[dict[str, Any]] = []
    for name in arm_names:
        ap_path = root / name / "agentic.json"
        if not ap_path.exists():
            continue
        rows = json.loads(ap_path.read_text())
        if rows:
            summaries.append(summarize_arm(name, rows))

    if not summaries:
        print(f"No agentic.json results found under {root}")
        return 0

    pairs: list[dict[str, Any]] = []
    if len(summaries) >= 2:
        base_arm = next((s for s in summaries if s["arm"] == args.baseline), summaries[0])
        for s in summaries:
            if s["arm"] != base_arm["arm"]:
                pairs.append(paired_task_tests(s, base_arm))

    md = render_markdown(summaries, pairs)
    print(md)
    if args.md_out:
        Path(args.md_out).write_text(md)
    if args.json_out:
        clean = [{k: v for k, v in s.items() if k != "_by_task"} for s in summaries]
        Path(args.json_out).write_text(json.dumps({"summaries": clean, "pairs": pairs}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
