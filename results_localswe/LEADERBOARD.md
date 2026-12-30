# LocalSWE Leaderboard (Live)

_Last updated: 2026-12-30. Hardware: Apple M5 Pro (`Mac17,8`), `64.0 GB` unified memory, `52.0 GiB` Metal wired cap, Splash `1.9.2` + DFlash2 via real Claude Code CLI (`claude -p`)._

## Status

- **Arm 1/9 (`qwen4-oq6e-xhigh-cc`):** In progress (Calibration Gate 2 runs upon completion).
- **Arms 2–5 (Part A — Offline Standard, `xhigh`):** `qwen4-ud-q4km-xhigh-cc`, `muse-int4-xhigh-cc`, `muse-ud-q6-xhigh-cc`, `muse-q8-xhigh-cc` — queued serially.
- **Arms 6–7 (Part B — Offline Push Harder + Subagents, `xhigh`):** `qwen4-oq6e-xhigh-cc-subagents`, `muse-best-xhigh-cc-subagents` — queued serially.
- **Arms 8–9 (Part C — Brave Web-Enabled A/B, `xhigh`):** `qwen4-oq6e-xhigh-cc-web`, `muse-best-xhigh-cc-web` — queued serially.

This file is automatically replaced by `scripts/localswe_report.py` output after each completed arm and milestone.
Read the full companion paper in **[`../PAPER.md`](../PAPER.md)**.
