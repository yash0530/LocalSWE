# LocalSWE

**A real-world local coding-agent benchmark for Apple Silicon. It evaluates open-weight models inside the real Claude Code CLI (`claude -p`) with unlimited turns, zero-contamination systems tasks, and low-level unified-memory / KV-cache / NVMe SSD telemetry.**

> **Read the living paper:** **[`PAPER.md`](PAPER.md)** · **Live leaderboard:** **[`results_localswe/LEADERBOARD.md`](results_localswe/LEADERBOARD.md)** · **Task suite:** **[`tasks_localswe/`](tasks_localswe/)** · **Runner:** **[`scripts/run_localswe_claude_code.py`](scripts/run_localswe_claude_code.py)**
>
> *Status:* The **25-task `LocalSWE` suite** (`1,089` hidden tests) and **Apple M5 Pro hardware / Splash `1.9.2` / SSD-swarm sweeps** are complete (`0` kernel panics, `0.0 MB` swap). The **11-arm real Claude Code CLI evaluation** comparing Qwen4-35B-A3B and Meta's Muse-Glimmer-1.5-30B is actively running serially. *(The earlier 40-task legacy study is archived at [`docs/LEGACY_40TASK_PAPER.md`](docs/LEGACY_40TASK_PAPER.md).)*

---

## Why LocalSWE?

Most local LLM leaderboards measure single-turn answers on datacenter GPUs or toy 5-tool loops. When we tested our earlier 40-task suite, both Qwen4-35B-A3B and Muse-Glimmer-1.5-30B nearly saturated it (`88.8–96.2%` functional pass, `16/40` tasks solved `12/12` times), while hard turn caps penalized deeper `xhigh` reasoning.

**LocalSWE** fixes that permanently:

- **Real coding harness — no toy loops:** Every trial executes inside **`claude -p`** (Claude Code CLI) with real bash/file editing, context compaction, optional parallel subagents (`Agent` tool), and optional Brave Search web tools — pinned cleanly to your local server via `llm-proxy.mjs`, or pointed at cloud **`claude-opus-5-6 --effort high`** for a direct apples-to-apples frontier comparison.
- **No artificial turn caps:** Unlimited turns (`--max-turns 0`) with a `4-hour` timeout per trial, so models are scored on engineering capability rather than running out of moves.
- **25 fresh, zero-contamination tasks (`1,089` hidden tests):** Spanning distributed consensus, compilers/VMs, wire protocols, SAT/optimization solvers, large-repo debugging, and security forensics. Every task passed a 5-critic audit and verified **Oracle = 1.0 / NOP = 0.0** across 3× determinism checks.
- **Honest statistics:** Strict `Pass@1` with **task-clustered bootstrap 95% CIs (`B=10,000`)**, `Pass^2`, `Pass@2`, **NOP-normalized partial gain** `(s - s_nop) / (1 - s_nop)`, and **exact task-level two-sided sign tests**.
- **Full Apple Silicon hardware telemetry:** Live wired-GPU memory guardrails, warm TTFT, prefill/decode throughput, KV-cache hit ratios, swap deltas, and kernel-panic checks.

## Task Suite (`tasks_localswe/` — `25` Tasks, `1,089` Hidden Tests)

| Pillar | Tasks | Examples |
|---|---:|---|
| **Distributed & DB** | 5 | Raft safety (`01`), MVCC/SSI (`02`), SWIM gossip (`13`), correlated SQL engine (`15`), clock-skew rate limiter (`25`) |
| **Compilers, PL & VMs** | 5 | Hindley-Milner let-poly (`03`), B+ tree crash WAL (`04`), bytecode VM + GC (`10`), SSA regalloc (`14`), WASM interpreter (`16`) |
| **Automata & Protocols** | 5 | Linear-time regex (`05`), HTTP/2 HPACK mux (`06`), 3-way git merge (`09`), TLS 1.3 handshake (`17`), binary wire fuzzer (`23`) |
| **Reasoning & Optim.** | 6 | CDCL SAT (`07`), work-stealing DAG (`08`), Merkle build graph (`11`), CRDT cursor (`12`), min-cost max-flow (`18`), PubGrub solver (`24`) |
| **Large-Repo & Security** | 4 | Billing ledger audit (`19`), event-broker replay (`20`), sandbox policy differential (`21`), forensic corrupt Git/SQLite pack (`22`) |

## Quick Start

```bash
git clone https://github.com/yash0530/LocalSWE.git
cd LocalSWE
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 1. Run a local model arm through real Claude Code CLI + Splash 1.9.2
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

# 2. Run the frontier reference (requires `claude auth login`)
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

# 3. Generate the statistically valid LocalSWE leaderboard
.venv/bin/python3 scripts/localswe_report.py --results-dir ./results_localswe_runs
```

## Hardware & Engine Snapshot (Apple M5 Pro 64 GB, Splash `1.9.2`)

Full details and charts are in **[`PAPER.md`](PAPER.md)**.

- **Prefill (`64K`):** Qwen4-35B-A3B `oQ6e` **`4,491 tok/s`** (`+82%` over Splash `1.7.8`) vs Muse-Glimmer-1.5-30B `INT4-Q4_K` **`868 tok/s`**.
- **Warm TTFT (`64K`):** Splash `1.9.2` **`57 ms`** (Qwen4) / **`168 ms`** (Muse INT4) — **`6.2–8.3×` faster** than `oMLX 0.8.10`.
- **Long Context (`3/3` recall, `0.0 MB` swap):** Qwen4 `oQ6e` **`610K` tokens** in `2.6 min` (`3,981 tok/s`, `39.79 GB` wired); Muse `INT4` **`512K` tokens** in `24.1 min` (`355 tok/s`, `30.06 GB` wired).
- **Real `0%`-Shared Multi-Agent + `64 GB` SSD Spillover:** Qwen4 `oQ6e` and Muse `Q8_0` both pass **`A=16/16 · B=12/12 · C=3/3`** (`0` panics, `0.0 MB` swap, `43.1–43.2 GB` peak wired).

## Legacy `localswe` CLI & 40-Task Telemetry Suite

The underlying Python package (`localswe`, formerly `m5bench`) retains the full 5-track hardware & oMLX telemetry suite (`localswe doctor`, `localswe run`, `localswe validate`, `localswe report`) and the archived 40-task results in [`results/LEADERBOARD.md`](results/LEADERBOARD.md) and [`docs/LEGACY_40TASK_PAPER.md`](docs/LEGACY_40TASK_PAPER.md).

## Running Tests

```bash
.venv/bin/pytest -v -k "not test_all_tasks_oracle_nop"
```

## License

MIT. See [`LICENSE`](LICENSE).
