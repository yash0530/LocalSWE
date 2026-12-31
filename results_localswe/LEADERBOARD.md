# LocalSWE Leaderboard

| Arm | Trials | Pass@1 (Cluster CI) | Pass^2 | Pass@2 | Partial | Norm Gain | Decode (t/s) | Solved/Hr | Wall (h) | Med Turns | Subs | Schema Err | Swap / Panics |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `claude-opus-5-6-high-cc` | 25 | **88.0%** (22/25) `[72.0, 100.0]` | — | — | 99.2% | **99.0%** | 0.0 | 6.81 | 3.23 | 9.0 | 0.0 | 0 | 0MB / 0 |
| `qwen4-oq6e-xhigh-cc` | 17 | **29.4%** (5/17) `[11.8, 52.9]` | — | — | 90.7% | **84.2%** | 112.2 | 0.42 | 11.87 | 66.0 | 0.2 | 0 | 568MB / 0 |

## Paired Task-Level Significance Tests (Clustered Bootstrap B=10,000 & Exact Sign Test)

| Comparison (A vs B) | Tasks | A>B / B>A / Tie | Sign p | Pass@1 Δ (95% CI) | Norm Gain Δ (95% CI) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `qwen4-oq6e-xhigh-cc` vs `claude-opus-5-6-high-cc` | 17 | 0 / 9 / 8 | `0.0039` | -52.9 pts `[-76.5, -29.4]` | -14.4 pts `[-25.3, -5.6]` |

## 5-Pillar Breakdown (Pass@1 / Norm Gain)

| Arm | Distributed & DB | Compilers, PL & VMs | Automata & Protocols | Reasoning & Optim. | Large-Repo & Security |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `claude-opus-5-6-high-cc` | 100% / 100% | 80% / 100% | 60% / 96% | 100% / 100% | 100% / 100% |
| `qwen4-oq6e-xhigh-cc` | 75% / 92% | 0% / 90% | 0% / 69% | 50% / 83% | — |
