# LocalSWE

**Author:** Yash Jain  
**Repository:** [`github.com/yash0530/LocalSWE`](https://github.com/yash0530/LocalSWE) · **Suite:** `tasks_localswe/` (`25` tasks, `1,089` hidden tests) · **Date:** December 30, 2026

---

## Abstract

LocalSWE evaluates open-weight coding models inside the real **Claude Code CLI (`claude -p`)** on bare-metal Apple Silicon. Every trial runs with **unlimited turns**, a **4-hour timeout**, isolated git sandboxes, protected-path integrity checks, and live unified-memory / KV-cache / NVMe SSD telemetry. The benchmark ships **25 zero-contamination systems tasks (`1,089` hidden tests)** scored with strict `Pass@1`, `Pass^2`, `Pass@2`, **NOP-normalized partial gain**, **task-clustered bootstrap 95% confidence intervals**, and **exact task-level two-sided sign tests**. This paper defines the harness, scoring model, experimental matrix across **9 local `xhigh` arms** (Qwen4-35B-A3B and Muse-Glimmer-1.5-30B on **Splash `1.9.2` + DFlash2**) plus a cloud **`claude-opus-5-6 --effort high`** reference, and the verified **Apple M5 Pro (`64 GB` UMA, `52.0 GiB` Metal wired cap)** inference baseline.

---

## 1. Why LocalSWE Exists

Standard local LLM benchmarks fail to reflect real agentic coding on Apple Silicon in four specific ways:

1. **Toy harnesses miss real agent dynamics.** Five-tool synthetic loops omit context compaction, real shell/file editing, subagent orchestration, and search integration. LocalSWE runs every model inside `claude -p`.
2. **Hard turn caps bias against reasoning.** Fixed turn ceilings terminate `xhigh` thinking runs mid-debug, conflating turn exhaustion with reasoning failure. LocalSWE enforces `--max-turns 0`.
3. **Saturated public suites hide real capability gaps.** Reused tasks leak into pretraining and collapse strong 30B–35B models into statistical noise. LocalSWE uses 25 freshly authored tasks covering consensus safety, compilers, wire protocols, optimization solvers, large-repo debugging, and forensics.
4. **Throughput numbers ignore unified-memory limits.** Datacenter tok/s benchmarks omit Apple Silicon's Metal wired cap, KV-cache eviction under independent parallel agents, and NVMe SSD spillover latency. LocalSWE instruments every layer end-to-end.

---

## 2. Harness & Task Suite

### 2.1 Execution Harness (`scripts/run_localswe_claude_code.py`)

| Parameter | Local Arms (`--mode local-splash`) | Frontier Reference (`--mode cloud-opus`) |
|---|---|---|
| Agent CLI | `claude -p` (Claude Code CLI) | `claude -p` (Claude Code CLI) |
| Endpoint | `http://127.0.0.1:8790` (`llm-proxy.mjs` → Splash `1.9.2` on `:8089`) | Anthropic OAuth (`claude-opus-5-6`) |
| Subagent routing | All `Agent` tool calls pinned to `:8790` | Same `claude-opus-5-6` model |
| Turn limit | `--max-turns 0` (unlimited) | `--max-turns 0` (unlimited) |
| Per-trial timeout | `14,400 s` (`4 h`) | `14,400 s` (`4 h`) |
| Trials per task | `1` (`25` tasks/arm, `--workers 2`; optional `t1` rerun on winners) | `1`–`2` |
| Sandbox | Isolated `mktemp` workspace + pristine copy + git baseline commit | Identical |
| Protected paths | Byte-for-byte check (`cmp -s`) on `tests/test_smoke.py` | Identical |
| Memory watchdog | `2 s` wired-RAM polling, hard abort at `49.0 GB` (`52.0 GiB` cap) | N/A |
| Web search | Off in Parts A/B; Brave Search API (`--allow-web`) in Part C | Optional |

Between every local arm, Splash stops cleanly (`wired_gb < 9.0`), `/tmp/bench_splash_cache/<arm>` is wiped, and diagnostic panic logs are verified at `0`.

### 2.2 The 25-Task Suite (`tasks_localswe/`, `1,089` Hidden Tests)

Every task was audited independently by five critics, stripped of spoiler comments (`# BUG:`, `TODO`), cleared of stray caches (`.pyc` / `.pytest_cache`), and verified across 3× determinism checks to satisfy **`Oracle = 1.0` / `NOP = 0.0`** (max oracle verifier runtime: `2.25 s`):

| Pillar | Tasks | Task IDs & Scope |
|---|---:|---|
| **Distributed & DB** | `5` | `01` Raft safety · `02` MVCC/SSI transactions · `13` SWIM gossip quorum · `15` correlated SQL engine · `25` clock-skew distributed rate limiter |
| **Compilers, PL & VMs** | `5` | `03` Hindley-Milner let-poly inference · `04` crash-safe B+ tree WAL · `10` bytecode VM with GC & closures · `14` SSA IR optimizer & regalloc · `16` WASM subset validator/interpreter |
| **Automata & Protocols** | `5` | `05` linear-time regex engine · `06` HTTP/2 HPACK stream mux · `09` 3-way git merge with renames · `17` TLS 1.3 record/HKDF handshake · `23` lock-free binary wire protocol fuzzer |
| **Reasoning & Optim.** | `6` | `07` CDCL SAT solver · `08` async work-stealing DAG executor · `11` Merkle incremental build graph · `12` CRDT text cursor · `18` min-cost max-flow scheduler · `24` PubGrub/SAT version solver |
| **Large-Repo & Security** | `4` | `19` billing ledger audit · `20` event-broker replay debugging · `21` sandbox policy parser differential · `22` forensic corrupt Git/SQLite pack recovery |
| **Total** | **`25`** | **`1,089` hidden tests** — pristine NOP baseline: **`26.46%` task-weighted mean** (`340 / 1,089 = 31.22%` raw) |

---

## 3. Scoring & Statistical Methodology (`scripts/localswe_report.py`)

Raw hidden-test pass rates distort difficulty across tasks with unequal starter-code baselines (e.g., task `05` passes `81/92` tests unmodified; task `01` passes `0/10`). LocalSWE eliminates that skew with four metrics:

- **Strict `Pass@1`:** Fraction of `50` trials where `functional_pass ∧ regression_pass ∧ scope_pass` (`reward = 1`).
- **`Pass^2` & `Pass@2`:** Task-level reliability (both trials pass) and capability ceiling (at least one trial passes).
- **NOP-Normalized Partial Gain:** Per-trial score rescaled relative to the verified pristine baseline:
  $$g = \frac{s - s_{\text{nop}}}{1 - s_{\text{nop}}}$$
  so `0%` means zero net progress beyond starter code and `100%` means every hidden test passes.
- **Task-Clustered Inference (No Pseudoreplication):** Paired trials are clustered by task before resampling. Uncertainty bounds use a **task-clustered bootstrap 95% CI (`B = 10,000`)**. Head-to-head arm comparisons use an **exact two-sided task-level sign test** on discordant tasks plus clustered bootstrap `Δ` CIs.

---

## 4. Experimental Design (8 Adaptive `xhigh` Arms + Frontier Reference)

Each local arm executes `25 × 1 = 25` unlimited-turn trials (`--workers 2`, Splash `1.9.2` + DFlash2 continuous batching) at **`--effort xhigh`** (`T = 1.0`, `top_p = 0.95`, `min_p = 0.0`; `top_k = 20` for Qwen4, `top_k = 64` for Muse; Muse runs `--language-only` with `dflash2-int4` draft):

| Part | Prompt & Tools | Arms | Research Question |
|---|---|---|---|
| **Part A (`4` + `1` cond.)** | Offline, `standard` | `qwen4-oq6e-xhigh-cc`, `qwen4-ud-q4km-xhigh-cc`, `muse-int4-xhigh-cc`, `muse-q8-xhigh-cc` *(+ `muse-ud-q6-xhigh-cc` if `Q8_0` beats `INT4` by ≥2 tasks)* | Best architecture and quantization at `xhigh` effort for hard coding. |
| **Part B (`2` arms)** | Offline, `push-subagents` | `qwen4-oq6e-xhigh-cc-subagents`, `muse-best-xhigh-cc-subagents` | Net accuracy gain (and token cost) of explicit parallel subagent delegation (`Agent` tool). |
| **Part C (`2` arms)** | Brave Search (`--allow-web`) | `qwen4-oq6e-xhigh-cc-web`, `muse-best-xhigh-cc-web` | Effect of live web search on solve rate, tool efficiency, and shortcutting. |
| **Reference (`1` arm)** | Cloud, `standard` | `claude-opus-5-6-high-cc` | Direct gap between top local 30B–35B weights and a frontier model. |

Part C uses the Brave Search API (`SEARCH_BACKEND=brave` via `llm-proxy.mjs`, key read from `~/.config/local-llm/brave_api_key`) and logs `web_search_requests` and `web_fetch_requests` per trial.

---

## 5. Apple M5 Pro Hardware & Engine Baseline

All benchmarks execute serially on bare-metal **Apple M5 Pro (`Mac17,8`, 18 CPU, 20 GPU, `64.0 GB` unified memory, `iogpu.wired_limit_mb=53248` = `52.0 GiB` Metal wired cap, `macOS 27.2.1`)** comparing **Qwen4-35B-A3B** (sparse `3B`-active MoE + SSD-offloaded PLE) against **Muse-Glimmer-1.5-30B** (dense `30B` multimodal) across **Splash `1.9.2` + DFlash2** and **`oMLX 0.8.10.dev1`**.

![Dense vs MoE architecture and memory geometry on M5 Pro](results_localswe/charts/01_arch_dense_vs_moe.png)

### 5.1 Stage 1 — Prefill, Decode, Warm TTFT & Engine Delta

Sparse activation dominates prompt ingestion: Qwen4 `oQ6e` prefills **`4.2–5.2×` faster** than Muse `INT4-Q4_K` at `16K–128K` context while Splash `1.9.2` delivers **`6.2–8.3×` lower warm TTFT** than `oMLX 0.8.10.dev1` (`+82%` faster Qwen4 prefill vs Splash `1.7.8`: `2,464` → `4,491 tok/s` at `64K`).

| Model / Engine Arm | Prefill `16K / 64K / 128K` (tok/s) | Cold Decode `2K / 16K / 64K / 128K` (tok/s) | `64K` Warm TTFT | `128K` Wired RAM | Exact Match (`40`) |
|---|---:|---:|---:|---:|---:|
| **`Qwen4 oQ6e` (Splash 1.9.2)** | **`4,563 / 4,491 / 4,363`** | **`178.3 / 137.6 / 150.4 / 123.2`** | **`57 ms`** | `36.36 GB` | `38/40` |
| `Muse INT4-Q4_K` (BF16 draft) | `1,033 / 868 / 735` | `158.6 / 105.6 / 109.3 / 79.9` | `168 ms` | `22.19 GB` | `39/40` |
| `Muse INT4-Q4_K` (INT4 draft) | `1,057 / 888 / 732` | `166.6 / 91.9 / 121.6 / 102.6` | `166 ms` | `22.11 GB` | `39/40` |
| `Muse INT4-Q4_K` (`kv4`) | `1,056 / 881 / 717` | `184.6 / 144.4 / 122.5 / 99.1` | `166 ms` | **`21.58 GB`** | `39/40` |
| `Muse INT4-Q4_K` (`act=bf16`) | `815 / 695 / 593` | `148.2 / 103.5 / 111.3 / 90.3` | `183 ms` | — | `39/40` |
| `Muse UD-Q6_K_XL` (Splash 1.9.2) | `831 / 717 / 608` | `95.4 / 65.3 / 75.1 / 59.2` | `249 ms` | `33.39 GB` | `39/40` |
| `Muse Q8_0` (Splash 1.9.2) | `933 / 751 / 634` | `100.3 / 61.0 / 67.5 / 56.0` | `413 ms` | `35.89 GB` | `39/40` |
| `Muse oQ4e` (Splash 1.9.2) | `881 / 797 / 674` | `140.7 / 98.7 / 87.3 / 83.3` | `296 ms` | `24.00 GB` | `38/40` |
| `Muse oQ4e` (`oMLX 0.8.10`) | `736 / 668 / 577` | `132.0 / 67.8 / 67.9 / 62.8` | `2,463 ms` | `29.67 GB` | `39/40` |
| `Muse oQ6e` (Splash 1.9.2) | `695 / 610 / 535` | `137.4 / 85.7 / 63.3 / 60.7` | `349 ms` | `30.21 GB` | `39/40` |
| `Muse oQ6e` (`oMLX 0.8.10`) | `654 / 596 / 499` | `101.0 / 60.2 / 52.1 / 63.4` | `2,158 ms` | `38.07 GB` | `39/40` |

![Splash 1.9.2 vs oMLX 0.8.10 engine and ablation comparison](results_localswe/charts/04_engines_and_ablations.png)

### 5.2 Stage 2 — Long Context (`256K–610K`, `3/3` Recall, `0.0 MB` Swap)

| Model (Splash `1.9.2`) | Context (`actual tokens`) | Cold Prefill (tok/s) | Cold Latency | Warm TTFT | Peak Wired | Recall | Swap |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`Qwen4 oQ6e`** | **`512K` (`610,415`)** | **`3,980.8`** | **`153.3 s` (`2.6 min`)** | **`85.6 ms`** | `39.79 GB` | `3/3` | `0.0 MB` |
| `Muse INT4-Q4_K` | `512K` (`512,726`) | `354.7` | `1,445.3 s` (`24.1 min`) | `316.6 ms` | `30.06 GB` | `3/3` | `0.0 MB` |
| `Qwen4 oQ6e` | `256K` (`256,367`) | `4,334.7` | `59.1 s` | `62.7 ms` | `42.00 GB` | `3/3` | `0.0 MB` |
| `Muse INT4-kv4` | `256K` (`249,726`) | `517.5` | `482.6 s` | `270.7 ms` | **`21.13 GB`** | `3/3` | `0.0 MB` |
| `Muse oQ6e` | `256K` (`249,726`) | `436.1` | `572.6 s` | `330.0 ms` | `30.12 GB` | `3/3` | `0.0 MB` |
| `Muse UD-Q6_K_XL` | `256K` (`249,726`) | `462.7` | `539.8 s` | `471.1 ms` | `32.90 GB` | `3/3` | `0.0 MB` |
| `Muse Q8_0` | `256K` (`249,726`) | `504.2` | `495.3 s` | `337.1 ms` | `35.66 GB` | `3/3` | `0.0 MB` |

![Context length and prefill speed gap between Qwen4 and Muse](results_localswe/charts/05_context_prefill_gap.png)

### 5.3 Stage 4 — `0%`-Shared Multi-Agent & `64 GB` NVMe SSD Spillover

Every simulated agent holds **0% shared prefix** with its peers, forcing full KV spillover to Splash's `64 GB` persistent NVMe SSD tier (`0` kernel panics, `0.0 MB` swap across all three arms):

| Arm (Splash `1.9.2`) | Burst Unrelated (`A`) | Turn-Taking SSD (`B`) | Hybrid (`C`) | `8×256K` R2 TTFT | `16×64K` (`M=1`) R2 TTFT | Peak Wired | Swap |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`Qwen4 oQ6e`** | **`16/16` (`80/80`)** | **`12/12` (`216/216`, all ≥99.8% cached)** | **`3/3`** | **`0.32 s`** | **`0.12 s`** | **`43.12 GB`** | `0.0 MB` |
| **`Muse Q8_0`** | **`16/16` (`80/80`)** | **`12/12` (`216/216`, all ≥99.8% cached)** | **`3/3`** | `0.53 s` | `0.39 s` | `43.21 GB` | `0.0 MB` |
| `Muse INT4-Q4_K` | `16/16` (`80/80`) | `11/11` ok (`10/11` ≥99.8% cached)\* | `3/3` | `0.45 s` | `0.28 s` | `43.35 GB` | `0.0 MB` |

*\*`Muse INT4-Q4_K` cell `12×64K` (`M=1`) saw one transient LRU eviction right after `8×256K` filled the `64 GB` tier (`49.16%` cached, `29.17 s` R2 TTFT).*

---

## 6. LocalSWE Results

Live leaderboard tracked at [`results_localswe/LEADERBOARD.md`](results_localswe/LEADERBOARD.md).

| Arm | Trials | Pass@1 (Cluster CI) | Partial | Norm Gain | Med Turns | Subs | Swap / Panics | Status |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`claude-opus-5-6-high-cc`** | `25` | **`88.0%`** (`22/25`) `[72.0, 100.0]` | `99.2%` | **`99.0%`** | `9.0` | `0.0` | `0MB / 0` | Complete (`1,084/1,089` tests) |
| **`muse-int4-xhigh-cc`** | `25` | **`48.0%`** (`12/25`) `[28.0, 68.0]` | `92.5%` | **`88.2%`** | `48.0` | `0.0` | `0MB / 0` | Complete (**Part A winner**, `1.31` solved/hr) |
| **`muse-q8-xhigh-cc`** | `25` | **`44.0%`** (`11/25`) `[24.0, 64.0]` | `96.9%` | **`94.2%`** | `43.0` | `0.0` | `0MB / 0` | Complete (`-4.8 pts` Norm Gain vs Opus) |
| **`qwen4-oq6e-xhigh-cc`** | `25` | **`36.0%`** (`9/25`) `[16.0, 56.0]` | `93.4%` | **`88.5%`** | `70.0` | `0.2` | `568MB / 0` | Complete (`100%` Large-Repo & Sec.) |
| **`qwen4-ud-q4km-xhigh-cc`** | `25` | **`36.0%`** (`9/25`) `[16.0, 56.0]` | `90.7%` | **`76.1%`** | `109.0` | `0.4` | `1836MB / 0` | Complete (higher variance) |
| `qwen4-oq6e-xhigh-cc-subagents` | — | — | — | — | — | — | — | Running |
| `muse-int4-xhigh-cc-subagents` | — | — | — | — | — | — | — | Queued |
| `qwen4-oq6e-xhigh-cc-web`, `muse-int4-xhigh-cc-web` | — | — | — | — | — | — | — | Queued |

*(Adaptive bracket: `muse-ud-q6-xhigh-cc` skipped because `muse-q8-xhigh-cc` [`11/25`] did not beat `muse-int4-xhigh-cc` [`12/25`] by ≥2 strict passes; `muse-int4-xhigh-cc` advances to Parts B & C.)*

**Methodological notes (Gate 2 audit):** Results are single-trial (`25` tasks/arm, exact task-level sign test `qwen4-oq6e` vs `claude-opus-5-6`: `0/13/12`, `p = 0.0002`, `-52.0 pts` Pass@1 / `-10.5 pts` Norm Gain). `claude-opus-5-6` runs at `high` effort vs local `xhigh` (verified on every Splash log request via `effort xhigh (chat_template_kwargs) · thinking on`). Two `SIGTERM`-interrupted rows from a manual pause were cleanly rerun per arm (`04,06` for Opus; `06,07` for Qwen4 `oQ6e`). Standard arms keep Claude Code's `Agent` tool available (subagent work may be excluded from parent turn/token counts), so Part B measures *explicit prompting* vs *default availability*. Single-stream latency is reported strictly from Stage 1/2 (`concurrency=1`); `workers=2` LocalSWE runs measure accuracy and batch throughput.

---

## 7. Reproducibility

```bash
git clone https://github.com/yash0530/LocalSWE.git
cd LocalSWE
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Run a local arm through real Claude Code CLI + Splash 1.9.2
.venv/bin/python3 scripts/run_localswe_claude_code.py \
  --mode local-splash \
  --prompt-style standard \
  --arm-name my-local-arm \
  --results-dir ./results_localswe_runs \
  --effort xhigh \
  --trials 2 \
  --max-turns 0 \
  --timeout-s 14400 \
  --hard-stop-wired-gb 49.0 \
  --resume

# Run the frontier reference (requires `claude auth login`)
.venv/bin/python3 scripts/run_localswe_claude_code.py \
  --mode cloud-opus \
  --cloud-model claude-opus-5-6 \
  --effort high \
  --prompt-style standard \
  --arm-name claude-opus-5-6-high-cc \
  --results-dir ./results_localswe_runs \
  --trials 2 \
  --max-turns 0 \
  --timeout-s 14400 \
  --resume

# Compute task-clustered LocalSWE leaderboard & sign tests
.venv/bin/python3 scripts/localswe_report.py --results-dir ./results_localswe_runs
```

Optional flags: `--prompt-style push-subagents` (explicit parallel subagent directive) and `--allow-web --proxy-log <path>` (Brave Search API via `llm-proxy.mjs`).
