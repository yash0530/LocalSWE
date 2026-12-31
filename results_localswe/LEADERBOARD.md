# LocalSWE Leaderboard

| Arm | Trials | Pass@1 (Cluster CI) | Pass^2 | Pass@2 | Partial | Norm Gain | Decode (t/s) | Solved/Hr | Wall (h) | Med Turns | Subs | Schema Err | Swap / Panics |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `claude-opus-5-6-high-cc` | 25 | **84.0%** (21/25) `[68.0, 96.0]` | — | — | 96.7% | **95.3%** | 0.0 | 6.71 | 3.13 | 8.0 | 0.0 | 0 | 0MB / 0 |
| `qwen4-oq6e-xhigh-cc` | 16 | **31.2%** (5/16) `[12.5, 56.2]` | — | — | 90.3% | **83.5%** | 112.9 | 0.46 | 10.88 | 63.0 | 0.2 | 0 | 568MB / 0 |

## Paired Task-Level Significance Tests (Clustered Bootstrap B=10,000 & Exact Sign Test)

| Comparison (A vs B) | Tasks | A>B / B>A / Tie | Sign p | Pass@1 Δ (95% CI) | Norm Gain Δ (95% CI) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `qwen4-oq6e-xhigh-cc` vs `claude-opus-5-6-high-cc` | 16 | 0 / 7 / 9 | `0.0156` | -43.8 pts `[-68.8, -18.8]` | -9.2 pts `[-25.1, +9.1]` |

## 5-Pillar Breakdown (Pass@1 / Norm Gain)

| Arm | Distributed & DB | Compilers, PL & VMs | Automata & Protocols | Reasoning & Optim. | Large-Repo & Security |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `claude-opus-5-6-high-cc` | 100% / 100% | 60% / 80% | 60% / 97% | 100% / 100% | 100% / 100% |
| `qwen4-oq6e-xhigh-cc` | 75% / 92% | 0% / 89% | 0% / 69% | 50% / 83% | — |
