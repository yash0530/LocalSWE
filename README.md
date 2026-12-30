# LocalSWE

**Coding-agent benchmark for Apple Silicon. Runs open-weight and frontier models inside real Claude Code CLI (`claude -p`) with unlimited turns, 25 zero-contamination systems tasks (`1,089` hidden tests), and unified-memory / KV-cache / NVMe SSD telemetry.**

**[Paper (`PAPER.md`)](PAPER.md)** · **[Live Leaderboard](results_localswe/LEADERBOARD.md)** · **[Tasks (`tasks_localswe/`)](tasks_localswe/)** · **[Runner](scripts/run_localswe_claude_code.py)**

---

## Core Design

- **Real coding harness:** Executes every trial in `claude -p` (file editing, bash, context compaction, `Agent` subagents, optional Brave Search) routed to local Splash `1.9.2` via `llm-proxy.mjs`, or directly to `claude-opus-5-6 --effort high`.
- **Unlimited turns:** `--max-turns 0` with a `14,400 s` (`4 h`) timeout per trial — zero artificial turn-cap failures.
- **Zero-contamination suite:** `25` tasks (`1,089` hidden tests), audited across five critics, `Oracle = 1.0 / NOP = 0.0` verified (3× determinism, max verifier runtime `2.25 s`).
- **Task-clustered statistics:** Strict `Pass@1` with `B = 10,000` bootstrap 95% CIs, `Pass^2`, `Pass@2`, **NOP-normalized partial gain** `(s - s_nop) / (1 - s_nop)`, and **exact two-sided task-level sign tests**.
- **Apple Silicon telemetry:** Wired-RAM watchdog (`49.0 GB` hard stop on `52.0 GiB` Metal cap), TTFT, prefill/decode throughput, KV hit ratios, swap deltas, and kernel-panic verification.

## Task Pillars (`25` Tasks, `1,089` Hidden Tests)

| Pillar | Tasks | Scope |
|---|---:|---|
| **Distributed & DB** | `5` | Raft safety (`01`), MVCC/SSI (`02`), SWIM gossip (`13`), correlated SQL (`15`), clock-skew rate limiter (`25`) |
| **Compilers, PL & VMs** | `5` | HM let-poly (`03`), B+ tree WAL (`04`), bytecode VM + GC (`10`), SSA regalloc (`14`), WASM interpreter (`16`) |
| **Automata & Protocols** | `5` | Linear regex (`05`), HTTP/2 HPACK (`06`), 3-way git merge (`09`), TLS 1.3 handshake (`17`), binary wire fuzzer (`23`) |
| **Reasoning & Optim.** | `6` | CDCL SAT (`07`), work-stealing DAG (`08`), Merkle build graph (`11`), CRDT cursor (`12`), min-cost max-flow (`18`), PubGrub solver (`24`) |
| **Large-Repo & Security** | `4` | Billing ledger audit (`19`), event-broker replay (`20`), sandbox policy diff (`21`), corrupt Git/SQLite forensics (`22`) |

## Verified M5 Pro Baseline (`64 GB` UMA, Splash `1.9.2`)

- **Prefill (`64K`):** Qwen4-35B-A3B `oQ6e` **`4,491 tok/s`** (`+82%` vs Splash `1.7.8`) vs Muse-Glimmer-1.5-30B `INT4-Q4_K` **`868 tok/s`**.
- **Warm TTFT (`64K`):** Splash `1.9.2` **`57 ms`** (Qwen4) / **`168 ms`** (Muse INT4) — **`6.2–8.3×` faster** than `oMLX 0.8.10`.
- **Long context (`3/3` recall, `0.0 MB` swap):** Qwen4 `oQ6e` **`610K` tokens** (`153.3 s`, `39.79 GB` wired); Muse `INT4` **`512K` tokens** (`1,445.3 s`, `30.06 GB` wired).
- **`0%`-shared multi-agent + `64 GB` SSD spillover:** Qwen4 `oQ6e` and Muse `Q8_0` both pass **`A=16/16 · B=12/12 · C=3/3`** (`0` panics, `0.0 MB` swap, `43.1–43.2 GB` peak wired).

Full tables and charts in **[`PAPER.md`](PAPER.md)**.

## Quick Start

```bash
git clone https://github.com/yash0530/LocalSWE.git
cd LocalSWE
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Local arm (Splash 1.9.2 via llm-proxy.mjs)
.venv/bin/python3 scripts/run_localswe_claude_code.py \
  --mode local-splash --prompt-style standard --arm-name my-local-arm \
  --results-dir ./results_localswe_runs --effort xhigh --trials 2 \
  --max-turns 0 --timeout-s 14400 --hard-stop-wired-gb 49.0 --resume

# Frontier reference (requires `claude auth login`)
.venv/bin/python3 scripts/run_localswe_claude_code.py \
  --mode cloud-opus --cloud-model claude-opus-5-6 --effort high \
  --prompt-style standard --arm-name claude-opus-5-6-high-cc \
  --results-dir ./results_localswe_runs --trials 2 \
  --max-turns 0 --timeout-s 14400 --resume

# Report
.venv/bin/python3 scripts/localswe_report.py --results-dir ./results_localswe_runs
```

## Tests

```bash
.venv/bin/pytest -v -k "not test_all_tasks_oracle_nop"
```

## License

MIT. See [`LICENSE`](LICENSE).
