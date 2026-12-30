# LocalSWE: Benchmarking Local Coding Agents on Apple Silicon Without Toy Loops or Saturated Tests

**Author:** Yash Patel (with autonomous instrumentation, auditing & verification via Antigravity)  
**Repository:** [`github.com/yash0530/LocalSWE`](https://github.com/yash0530/LocalSWE) · **Suite:** `LocalSWE` (`tasks_localswe/`) · **Last Updated:** December 30, 2026 *(living paper — updated as Arms 1–11 complete)*

> **Status:** The **25-task LocalSWE suite** (`1,089` hidden tests), **real Claude Code CLI harness**, and **Apple M5 Pro hardware/Splash `1.9.2`/SSD-swarm benchmarks** are complete and verified (`0` kernel panics). The **11-arm LocalSWE coding evaluation** is actively running serially inside real Claude Code CLI (`Arm 1/11: qwen4-oq6e-xhigh-cc` is running now). Results below update automatically after each milestone.
> *(The earlier legacy 40-task study is archived at [`docs/LEGACY_40TASK_PAPER.md`](docs/LEGACY_40TASK_PAPER.md).)*

---

## Why We Built This

If you run local coding models on a MacBook Pro, existing leaderboards leave you guessing. Public benchmarks measure single-turn answers on datacenter GPUs, and when we built our earlier 40-task legacy suite (`docs/LEGACY_40TASK_PAPER.md`), it taught us a hard lesson: **both Qwen4-35B-A3B and Meta's Muse-Glimmer-1.5-30B nearly saturated it.**

When we audited the legacy 40-task suite across five Muse runs and Qwen4 `oQ6e`, four problems stood out:

1. **Too easy to separate strong 30B–35B models:** Functional pass rates clustered around `95–96%` on Muse and `88.8%` on Qwen4, and `16/40` tasks were solved `12/12` times across every quant and setting we tried.
2. **Artificial harness ceilings penalized deeper thinking:** Hard turn caps caused `xhigh` reasoning runs to run out of turns (`2` → `9` turn-limit hits on Muse INT4), making a smarter thinking mode look *worse* than `high`.
3. **Brittle grading quirks distorted strict scores:** Over a dozen Muse failures came from strict `reverse_test_pass` formatting checks rather than real bugs.
4. **A 5-tool toy loop isn't how real developers work:** Developers don't run a stripped-down toy loop — they run a real coding harness like **Claude Code** with context compaction, real file editing/bash tools, optional parallel subagents, and web search.

**LocalSWE** fixes all four issues. It is a permanent, reusable, zero-contamination benchmark we can run every time a new open-weight model drops — and compare directly against frontier cloud models like **Claude Opus 5.6 (`high`)** using the exact same CLI harness.

---

## How LocalSWE Works

### 1. Real Coding Harness — Zero Toy Loops
Every trial runs inside the real **Claude Code CLI (`claude -p`)** via `scripts/run_localswe_claude_code.py`:

- **Local models (`--mode local-splash`):** All traffic — including any spawned subagents (`Agent` tool) — is routed through `llm-proxy.mjs` on `127.0.0.1:8790` into **Splash `1.9.2` + DFlash2** running natively on Apple Silicon.
- **Frontier baseline (`--mode cloud-opus`):** Runs the exact same tasks and prompts on real Anthropic `claude-opus-5-6 --effort high` so we can measure exactly how far local open-weight models trail a frontier model.
- **No artificial turn caps:** `--max-turns 0` (unlimited turns) with a generous `4-hour` timeout per trial, so models are judged on actual engineering capability instead of running out of moves mid-debug.
- **Clean hardware guardrails:** Real-time wired-RAM watchdog (`49.0 GB` hard stop on a `52.0 GiB` Metal cap), zero leftover caches between arms, and automatic kernel-panic / swap checks.

### 2. The 25-Task Suite (`1,089` Hidden Tests)
Every task in `tasks_localswe/` was built fresh for LocalSWE, audited by five independent critics, stripped of `# BUG:` / `TODO` spoilers, and verified against the **Oracle = 1.0 / NOP = 0.0** invariant across 3× determinism checks (`max oracle verifier runtime = 2.25s`, `0` stray `__pycache__` leaks):

| Pillar | Tasks | What It Tests |
|---|---:|---|
| **Distributed & DB** | `5` | Raft consensus safety (`01`), MVCC/SSI transactions (`02`), SWIM gossip quorum (`13`), correlated SQL engine (`15`), clock-skewed distributed rate limiter (`25`) |
| **Compilers, PL & VMs** | `5` | Hindley-Milner let-poly type inference (`03`), crash-safe B+ tree WAL (`04`), bytecode VM with GC & closures (`10`), SSA IR optimizer & register allocator (`14`), WASM subset validator/interpreter (`16`) |
| **Automata & Protocols** | `5` | Linear-time regex engine (`05`), HTTP/2 HPACK stream mux (`06`), 3-way git merge with renames (`09`), TLS 1.3 record/HKDF handshake (`17`), lock-free binary wire protocol fuzzer (`23`) |
| **Reasoning & Optim.** | `6` | CDCL SAT solver (`07`), async work-stealing DAG executor (`08`), Merkle incremental build graph (`11`), CRDT text cursor (`12`), min-cost max-flow scheduler (`18`), PubGrub/SAT dependency version solver (`24`) |
| **Large-Repo & Security** | `4` | Billing ledger audit across a large repo (`19`), event-broker replay debugging (`20`), sandbox policy parser differential (`21`), forensic corrupt Git/SQLite pack recovery (`22`) |
| **Total** | **`25`** | **`1,089` hidden tests** (pristine NOP mean: `26.46%` task-weighted; `340/1,089 = 31.22%` raw) |

### 3. Honest, Non-Inflated Scoring (`scripts/localswe_report.py`)
A task like the linear-time regex engine starts with `81/92` tests already passing on the buggy starter code, whereas Raft starts at `0/10`. Reporting raw test pass percentages would hide real progress. Instead, LocalSWE reports:

- **Strict `Pass@1`** (`2` trials per task = `50` trials per arm) with **task-clustered bootstrap 95% CIs (`B=10,000`)** — no pseudoreplicating paired trials as independent tasks.
- **`Pass^2`** (both attempts pass — reliability) and **`Pass@2`** (at least one passes — capability ceiling).
- **NOP-Normalized Partial Gain:** `(score - score_nop) / (1 - score_nop)` so every task contributes fairly from `0%` (no progress beyond starter code) to `100%` (all hidden tests pass).
- **Exact task-level two-sided sign test** for head-to-head comparisons between arms.

---

## The 11-Arm Experimental Matrix

Every arm runs `25` tasks × `2` trials = **`50` unlimited-turn trials** inside real Claude Code on Splash `1.9.2`:

| Part | Mode & Prompt | Arms | Question Answered |
|---|---|---|---|
| **Part A (7 arms)** | Offline, `standard` prompt | Qwen4: `oQ6e xhigh`, `oQ6e high`, `UD-Q4_K_M xhigh`<br>Muse: `INT4 xhigh`, `INT4 high`, `UD-Q6_K_XL xhigh`, `Q8_0 xhigh` | Which model, quant, and thinking effort actually wins hard real-world coding? |
| **Part B (2 arms)** | Offline, `push-subagents` prompt | `qwen4-oq6e-xhigh-cc-subagents`, `muse-best-cc-subagents` | Does explicitly asking the agent to push harder and spawn parallel subagents improve accuracy? |
| **Part C (2 arms)** | Brave Search web-enabled (`--allow-web`) | `qwen4-oq6e-xhigh-cc-web`, `muse-best-cc-web` | Does real web search help local models — or do they waste turns / try to look up answers? |
| **Tier 3 (ready)** | Cloud reference (`--mode cloud-opus`) | `claude-opus-5-6 --effort high` | Exactly how much do the best local 30B–35B models trail a frontier model? |

*(Brave Search uses the verified local API key in `~/.config/local-llm/brave_api_key` via `llm-proxy.mjs`; DuckDuckGo HTML fallback currently serves HTTP 202 bot checks. Web search/fetch counts are logged per trial.)*

---

## Hardware & Inference Engine Findings (Verified on M5 Pro 64 GB)

Before launching LocalSWE, we ran a full controlled hardware sweep on an **Apple M5 Pro (`Mac17,8`, 18 CPU, 20 GPU, 64.0 GB unified memory, `iogpu.wired_limit_mb=53248` = `52.0 GiB` Metal wired cap, `macOS 27.2.1`)** comparing **Qwen4-35B-A3B** (sparse 3B-active MoE with SSD-offloaded PLE) against **Muse-Glimmer-1.5-30B** (dense 30B multimodal) across **Splash `1.9.2` + DFlash2** and **`oMLX 0.8.10.dev1`**.

![Dense vs MoE architecture and memory geometry on M5 Pro](results_localswe/charts/01_arch_dense_vs_moe.png)

### Stage 1: Speed, Memory & Engine Comparison (Splash `1.9.2` vs `oMLX 0.8.10`)

The single biggest takeaway in plain English: **because Qwen4 only activates ~3B parameters per token while Muse activates all 30B, Qwen4 reads long codebases ~4–6× faster than Muse — even though Muse's INT4 weights take less RAM.** Meanwhile, **Splash `1.9.2` crushes `oMLX 0.8.10` on warm time-to-first-token (TTFT) by `6.2–8.3×`**, and Splash `1.9.2` boosted Qwen4's own prefill by **`+82%`** over Splash `1.7.8` (`2,464` → `4,491 tok/s` at 64K).

| Model / Engine Arm | Prefill `16K / 64K / 128K` (tok/s) | Cold Decode `2K / 16K / 64K / 128K` (tok/s) | `64K` Warm TTFT | `128K` Wired RAM | Track Q (`40`) |
|---|---:|---:|---:|---:|---:|
| **`Qwen4 oQ6e` (Splash 1.9.2)** | **`4,563 / 4,491 / 4,363`** | **`178.3 / 137.6 / 150.4 / 123.2`** | **`57 ms`** | `36.36 GB` | *(v2.0.0: 38/40)* |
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

### Stage 2: Long Context (Up to `610K` Tokens, `3/3` Needle Recall, `0 MB` Swap)

Reading a fresh half-million-token prompt is where sparse MoE vs dense really shows up in wall-clock time:

| Model (Splash `1.9.2`) | Context (`actual tokens`) | Cold Prefill (tok/s) | Cold Wait | Warm TTFT | Peak Wired | Recall | Swap |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`Qwen4 oQ6e`** | **`512K` (`610,415`)** | **`3,980.8`** | **`2.6 min` (`153.3 s`)** | **`85.6 ms`** | `39.79 GB` | `3/3` | `0.0 MB` |
| `Muse INT4-Q4_K` | `512K` (`512,726`) | `354.7` | `24.1 min` (`1,445.3 s`) | `316.6 ms` | `30.06 GB` | `3/3` | `0.0 MB` |
| `Qwen4 oQ6e` | `256K` (`256,367`) | `4,334.7` | `59.1 s` | `62.7 ms` | `42.00 GB` | `3/3` | `0.0 MB` |
| `Muse INT4-kv4` | `256K` (`249,726`) | `517.5` | `482.6 s` | `270.7 ms` | **`21.13 GB`** | `3/3` | `0.0 MB` |
| `Muse oQ6e` | `256K` (`249,726`) | `436.1` | `572.6 s` | `330.0 ms` | `30.12 GB` | `3/3` | `0.0 MB` |
| `Muse UD-Q6_K_XL` | `256K` (`249,726`) | `462.7` | `539.8 s` | `471.1 ms` | `32.90 GB` | `3/3` | `0.0 MB` |
| `Muse Q8_0` | `256K` (`249,726`) | `504.2` | `495.3 s` | `337.1 ms` | `35.66 GB` | `3/3` | `0.0 MB` |

![Context length and prefill speed gap between Qwen4 and Muse](results_localswe/charts/05_context_prefill_gap.png)

### Stage 4: Real `0%`-Shared Multi-Agent & `64 GB` SSD Spillover (Splash `1.9.2`)

To test realistic multi-agent workloads instead of fake identical prefixes, every simulated agent in Stage 4 holds **0% shared prefix** with its peers while overflowing onto Splash's persistent NVMe SSD KV cache tier (`0` kernel panics, `0.0 MB` swap across all three arms):

| Arm (Splash `1.9.2`) | Scenario A (Burst Unrelated) | Scenario B (Turn-Taking SSD) | Scenario C (Hybrid) | `8×256K` R2 TTFT | `16×64K` (`M=1`) R2 TTFT | Peak Wired | Swap |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`Qwen4 oQ6e`** | **`16/16` (`80/80`)** | **`12/12` (`216/216`, all ≥99.8% cached)** | **`3/3`** | **`0.32 s`** | **`0.12 s`** | **`43.12 GB`** | `0.0 MB` |
| **`Muse Q8_0`** | **`16/16` (`80/80`)** | **`12/12` (`216/216`, all ≥99.8% cached)** | **`3/3`** | `0.53 s` | `0.39 s` | `43.21 GB` | `0.0 MB` |
| `Muse INT4-Q4_K` | `16/16` (`80/80`) | `11/11` ok (`10/11` ≥99.8% cached)* | `3/3` | `0.45 s` | `0.28 s` | `43.35 GB` | `0.0 MB` |

*\*One cell (`12×64K`, `M=1`) on `Muse INT4-Q4_K` hit a transient LRU eviction right after `8×256K` filled the 64 GB tier (`49.16%` cached, `29.17 s` R2 TTFT).*

*(Legacy 40-task comparison charts are archived in `results_localswe/charts/02_head_to_head_table.png` and `03_accuracy_velocity_and_cats.png` for reference — LocalSWE replaces those saturated scores below.)*

---

## Live LocalSWE Leaderboard (Real Claude Code CLI)

*Updated incrementally as each arm completes. See [`results_localswe/LEADERBOARD.md`](results_localswe/LEADERBOARD.md) for the live tracker.*

- **Arm 1/11 (`qwen4-oq6e-xhigh-cc`):** Running now (`standard`, unlimited turns, `4h` timeout per trial, Splash `1.9.2` + `llm-proxy.mjs`).
- **Arms 2–11:** Queued strictly serially after Arm 1 passes Calibration Gate 2.

---

## Reproducing LocalSWE & Running Claude Opus 5.6 (`high`)

```bash
# 1. Inspect or re-run the report on any results folder
.venv/bin/python3 scripts/localswe_report.py --results-dir /path/to/results_localswe

# 2. Run a local model arm through real Claude Code + Splash 1.9.2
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

# 3. Run the frontier reference (requires `claude auth login`)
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
```

*(Add `--prompt-style push-subagents` to test explicit subagent delegation, or `--allow-web --proxy-log <path>` with `SEARCH_BACKEND=brave` to run the web-enabled A/B.)*
